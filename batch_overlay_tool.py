# -*- coding: utf-8 -*-
"""
Batch Overlay Tool
========================
Quy trình làm việc (4 tab bên phải):
  1. Hàng đợi   : danh sách thư mục video nguồn, chạy lần lượt xong thư mục này tự sang thư mục kế
  2. Layer      : chỉnh kích thước / vị trí / độ mờ cho NỀN, VIDEO NGUỒN, HIỆU ỨNG
  3. Key màu    : hút màu phông xanh kiểu Ultra Key
  4. Render     : GPU / CPU, số video chạy song song
Màn hình xem trước bên trái: chọn layer rồi kéo chuột để dời, lăn chuột để zoom.
Có nút đổi giao diện Sáng / Tối.

Cần: Python 3.12, tkinter, requirements.txt và FFmpeg (xem README.md)
"""
import os
import re
import sys
import json
import time
import queue
import random
import shutil
import filecmp
import base64
import threading
import tempfile
import statistics
import math
import hashlib
import updater
from pathlib import Path
from collections import deque
from datetime import datetime, timedelta, timezone
import io
try:
    from PIL import Image, ImageTk, ImageFilter
except ImportError:
    Image = ImageTk = None
import subprocess
from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED

try:
    import tkinter as tk
    from tkinter import ttk, filedialog, messagebox, colorchooser, simpledialog
    import update_ui
    from ui_fonts import configure_fonts, ui_font
except ImportError:  # chỉ để import được phần core khi test
    tk = None

# ----------------------------------------------------------------------------
# Cấu hình chung
# ----------------------------------------------------------------------------
VIDEO_EXT = ('.mp4', '.mov', '.mkv', '.avi', '.webm', '.m4v', '.flv', '.wmv')
APP_DIR = os.path.dirname(sys.executable) if getattr(sys, 'frozen', False) else os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(APP_DIR, 'batch_overlay_tool_config.json')
PRESETS_PATH = os.path.join(APP_DIR, 'batch_overlay_tool_presets.json')
NOWIN = getattr(subprocess, 'CREATE_NO_WINDOW', 0)

TRIM_OFF = 'Không cắt'
TRIM_CUSTOM = 'Tự nhập đầu và cuối'
TRIM_DROP = 'Bỏ 5 giây đầu'
TRIM_KEEP = 'Chỉ lấy 5 giây đầu'
TRIM_CHOICES = (TRIM_OFF, TRIM_CUSTOM, TRIM_DROP, TRIM_KEEP)
TRIM_FIELDS = ('trim_start', 'trim_end')
TRIM_SECONDS = 5.0
TRIM_INPUT = re.compile(r'[0-9]{0,9}([.,][0-9]{0,6})?')
SHORT_SOURCE = 'Video dài tối đa 5 giây. Tool sẽ bỏ qua video này.'

DEFAULTS = dict(
    bg_dir='', fx_dir='', out_dir='',
    trim_mode=TRIM_OFF, trim_start=0., trim_end=0.,
    fx2_enabled=False, fx2_path='',
    fx2_scale=100, fx2_cx=50, fx2_cy=50, fx2_opacity=100,
    fx2_auto_key=True, fx2_key_color='#00FF00', fx2_tolerance=8,
    fx2_softness=0, fx2_choke=0, fx2_feather=0, fx2_spill=True,
    canvas='1920x1080 (ngang)',
    # nền: zoom >= 100%, lệch 0..100 (50 = giữa)
    bg_scale=100, bg_ox=50, bg_oy=50, bg_opacity=100, bg_blur=0,
    # video nguồn: kích thước % so với khung, tâm X/Y % của khung
    src_mode='Vừa khung (fit)', src_scale=100, src_cx=50, src_cy=50, src_opacity=100,
    # hiệu ứng
    fx_scale=100, fx_cx=50, fx_cy=50, fx_opacity=100,
    key_color='#00FF00', tolerance=8, softness=0, choke=0, feather=0, spill=True,
    key_mode='Giữ màu hiệu ứng', auto_key=True,
    fx_random=True, fx_selected='',
    encoder='Tự động (ưu tiên GPU)', speed='Nhanh nhất', workers=2, hwdec=True,
    auto_resources=True,
    gpu_processing=True,
    bg_proxy=True,
    skip_done=True,
)

FOLDER_VISUAL_KEYS = ('canvas', 'src_mode', 'key_color', 'tolerance', 'softness',
                      'choke', 'feather', 'spill', 'key_mode', 'auto_key',
                      'fx_random', 'fx_selected') + tuple(
    key for key in DEFAULTS if key.startswith(('bg_', 'src_', 'fx_', 'fx2_'))
    and key.rsplit('_', 1)[-1] in ('scale', 'ox', 'oy', 'cx', 'cy', 'opacity', 'blur'))


FOLDER_VISUAL_KEYS += tuple(k for k in DEFAULTS if k.startswith('fx2_') and k not in FOLDER_VISUAL_KEYS)
FOLDER_VISUAL_KEYS += ('bg_dir', 'fx_dir', 'out_dir', 'trim_mode') + TRIM_FIELDS


def folder_identity(folder):
    return os.path.normcase(os.path.abspath(os.path.normpath(folder)))


def folder_label(folder):
    path = os.path.normpath(folder)
    parent, name = os.path.basename(os.path.dirname(path)), os.path.basename(path)
    return os.path.join(parent, name) if parent else name or path


def folder_params(params, folder):
    result = dict(params)
    profile = params.get('_folder_profiles', {}).get(folder_identity(folder), {})
    result.update({key: profile[key] for key in FOLDER_VISUAL_KEYS if key in profile})
    return result


def output_directory(params, folder):
    destination = params.get('out_dir', '').strip()
    return os.path.abspath(destination or os.path.join(folder, 'output'))


def seconds_text(seconds):
    return f'{seconds:.6f}'.rstrip('0').rstrip('.')


def active_trim_pair(profile):
    """Use only effective numeric cuts, never the disabled custom fields."""
    mode = profile.get('trim_mode', TRIM_OFF)
    if mode == TRIM_CUSTOM:
        return tuple(profile.get(key, 0.) for key in TRIM_FIELDS)
    if mode == TRIM_DROP:
        return TRIM_SECONDS, 0.
    return 0., 0.


def queue_trim_values(profile):
    if profile.get('trim_mode') == TRIM_KEEP:
        # Tail length varies per video, so there is no fixed number of seconds.
        return '0', f'Giữ {seconds_text(TRIM_SECONDS)}s đầu'
    return tuple(seconds_text(value) for value in active_trim_pair(profile))


def edited_trim_pair(profile, field, text):
    """An empty or unchanged cell leaves its original trim mode intact."""
    text = text.strip()
    if not text:
        return None
    if not TRIM_INPUT.fullmatch(text) or text in (',', '.'):
        raise ValueError('Nhập số giây không âm, ví dụ 1,5.')
    values = list(active_trim_pair(profile))
    index = TRIM_FIELDS.index(field)
    seconds = float(text.replace(',', '.'))
    if seconds == values[index] and profile.get('trim_mode') != TRIM_KEEP:
        return None
    values[index] = seconds
    return tuple(values)


def trim_label(params):
    if params['trim_mode'] != TRIM_CUSTOM:
        return params['trim_mode']
    return (f"Cắt đầu {seconds_text(params['trim_start'])} giây, "
            f"cuối {seconds_text(params['trim_end'])} giây")


def short_source_message(params):
    if params['trim_mode'] != TRIM_CUSTOM:
        return SHORT_SOURCE
    total = seconds_text(params['trim_start'] + params['trim_end'])
    return f'Bỏ qua video vì tổng thời gian cắt ({total} giây) bằng hoặc dài hơn video.'


def output_stem(params, source):
    # A previous full-length export must not satisfy "skip done" for a cut.
    suffix = {TRIM_DROP: '_bo5s', TRIM_KEEP: '_dau5s'}.get(params['trim_mode'], '')
    if params['trim_mode'] == TRIM_CUSTOM:
        start, end = params['trim_start'], params['trim_end']
        if start == TRIM_SECONDS and not end:
            suffix = '_bo5s'
        elif start or end:
            suffix = f'_cat_{seconds_text(start)}s_{seconds_text(end)}s'
    return os.path.splitext(os.path.basename(source))[0] + suffix


def migrate_folder_profiles(cfg):
    """Preserve the actual destination produced by the pre-5.4 shared-output UI."""
    profiles = cfg.get('folder_settings', {})
    folders = list(cfg.get('queue', []))
    names = [os.path.basename(f.rstrip('\\/')) or f for f in folders]
    result = {}
    for folder in dict.fromkeys(folders + list(profiles)):
        key = folder_identity(folder)
        if key in result:
            continue
        values = dict(profiles.get(key, profiles.get(folder, {})))
        for name in ('bg_dir', 'fx_dir'):
            values.setdefault(name, cfg.get(name, ''))
        if 'out_dir' not in values:
            root = cfg.get('out_dir', '').strip()
            name = os.path.basename(folder.rstrip('\\/')) or folder
            index = next((i for i, f in enumerate(folders) if folder_identity(f) == key), None)
            sub = f'{name}_{index+1}' if index is not None and names.count(name) > 1 else name
            values['out_dir'] = os.path.join(root, sub) if root else ''
        try:
            result[key] = visual_settings(validate_preset(dict(DEFAULTS, **visual_settings(dict(cfg, **values)))))
        except (ValueError, TypeError):
            result[key] = visual_settings(dict(DEFAULTS, out_dir=''))
    return result


def visual_settings(params):
    return {key: params.get(key, DEFAULTS[key]) for key in FOLDER_VISUAL_KEYS}

CANVAS_CHOICES = ['1920x1080 (ngang)', '1080x1920 (dọc)', '1280x720 (ngang)', '720x1280 (dọc)']
SRC_MODES = ['Vừa khung (fit)', 'Phủ kín (fill)']
ENC_LABELS = {'Tự động (ưu tiên GPU)': 'auto', 'NVIDIA NVENC': 'nvenc',
              'Intel QuickSync': 'qsv', 'AMD AMF': 'amf', 'CPU (x264)': 'cpu'}
SPEED_LABELS = {'Nhanh nhất': 'fast', 'Cân bằng': 'balanced', 'Chính xác (chậm)': 'precise'}

LAYER_DEFAULTS = {
    'bg': dict(bg_scale=100, bg_ox=50, bg_oy=50, bg_blur=0),
    'src': dict(src_scale=100, src_cx=50, src_cy=50),
    'fx': dict(fx_scale=100, fx_cx=50, fx_cy=50),
    'fx2': dict(fx2_scale=100, fx2_cx=50, fx2_cy=50),
}
LAYER_NAMES = {'bg': 'Nền', 'src': 'Video nguồn', 'fx': 'Hiệu ứng 1', 'fx2': 'Hiệu ứng 2'}
LAYER_COLORS = {'bg': '#ff9f1a', 'src': '#3fb950', 'fx': '#00d4ff', 'fx2': '#e879f9'}

THEMES = {
    'dark': dict(bg='#1e1f22', panel='#2b2d31', fg='#e6e6e6', muted='#9aa0a6', field='#35373c',
                 accent='#4f8cff', trough='#3a3d43', sel='#3b5bdb', textbg='#141517',
                 canvas='#111214', border='#42454c', ok='#3fb950', err='#f85149'),
    'light': dict(bg='#eef0f3', panel='#ffffff', fg='#1f2328', muted='#6b7280', field='#ffffff',
                  accent='#2563eb', trough='#cfd4dc', sel='#bfdbfe', textbg='#ffffff',
                  canvas='#d9dce1', border='#c4c9d2', ok='#1a7f37', err='#cf222e'),
}


def find_bin(name):
    exe = name + ('.exe' if os.name == 'nt' else '')
    cands = [os.path.join(APP_DIR, exe), os.path.join(APP_DIR, 'ffmpeg', 'bin', exe)]
    local = os.environ.get('LOCALAPPDATA')
    if local:
        base = os.path.join(local, 'Programs', 'YouTubeTools')
        cands += [os.path.join(base, exe), os.path.join(base, 'ffmpeg', exe)]
    for c in cands:
        if os.path.isfile(c):
            return c
    return shutil.which(name)


FFMPEG = find_bin('ffmpeg')
FFPROBE = find_bin('ffprobe')


def default_config():
    return dict(DEFAULTS, theme='dark', queue=[], folder_settings={})


def load_config():
    cfg = default_config()
    try:
        with open(CONFIG_PATH, 'r', encoding='utf-8') as f:
            cfg.update(json.load(f))
    except Exception:
        pass
    if cfg.get('canvas') not in CANVAS_CHOICES:  # bản cũ có thể còn 4K
        cfg['canvas'] = DEFAULTS['canvas']
    if cfg.get('src_mode') not in SRC_MODES:
        cfg['src_mode'] = DEFAULTS['src_mode']
    if cfg.get('trim_mode') not in TRIM_CHOICES:
        cfg['trim_mode'] = TRIM_OFF
    for key in TRIM_FIELDS:
        if not valid_trim_seconds(cfg.get(key)):
            cfg[key] = DEFAULTS[key]
    return cfg


def reset_on_exit(directory, config_path, story=None):
    """Reset just the three working files, preserving one backup of each changed file."""
    import story_batch as batch
    from story_groups import save_queue
    from story_render import save_json

    root = Path(directory)
    config = Path(config_path)
    project = root / 'batch_overlay_story.json'
    queue_path = root / 'batch_overlay_story_queue.json'
    backup = root / 'Phien-truoc'
    # Stage the defaults first. Never scan or modify media folders or saved projects.
    with tempfile.TemporaryDirectory(dir=root, prefix='.reset_') as tmp:
        stage = Path(tmp)
        # Tk stores some integer defaults as floats. An idle open/close must not
        # overwrite the last useful backup just because 100 became 100.0.
        try:
            unchanged = json.loads(config.read_text(encoding='utf-8-sig')) == default_config()
        except (ValueError, FileNotFoundError):
            unchanged = False
        if not unchanged:
            save_json(default_config(), stage / config.name)
        if project.is_file():
            if story is not None:
                motions = story.p['motions']
            else:
                # The editor is lazy. Closing from mode 1 must reset mode 2 too.
                try:
                    data = batch.read_session(project)
                    motions = data['jobs'][data['index']]['project']['motions']
                except ValueError:
                    motions = ()  # Keep the unreadable file in the backup.
            batch.save_session(batch.session(motions), stage / project.name)
        if queue_path.is_file():
            save_queue([], stage / queue_path.name)

        changed = []
        for target in (config, project, queue_path):
            fresh = stage / target.name
            if not target.is_file() or not fresh.is_file() or filecmp.cmp(target, fresh, shallow=False):
                continue
            backup.mkdir(exist_ok=True)
            name = 'Lam-anh.story.json' if target == project else target.name
            # Finish all backups before touching the live files.
            copy = stage / (name + '.backup')
            shutil.copyfile(target, copy)
            os.replace(copy, backup / name)
            changed.append((target, backup / name))
        replaced = []
        try:
            for target, saved in changed:
                os.replace(stage / target.name, target)
                replaced.append((target, saved))
        except OSError:
            for target, saved in reversed(replaced):
                os.replace(saved, target)
            raise


def valid_trim_seconds(value):
    return type(value) in (int, float) and 0 <= value < 1_000_000_000


def with_queue_trim(profiles, folders, trim_start, trim_end):
    """Stage only the trim fields for the folders currently in the queue."""
    if not all(valid_trim_seconds(value) for value in (trim_start, trim_end)):
        raise ValueError('Số giây cắt đầu và cuối phải là số không âm.')
    updated = {key: dict(profile) for key, profile in profiles.items()}
    for folder in folders:
        profile = updated.setdefault(folder_identity(folder), {})
        profile.update(trim_mode=TRIM_CUSTOM, trim_start=round(trim_start, 6),
                       trim_end=round(trim_end, 6))
    return updated


def validate_preset(values):
    if not isinstance(values, dict):
        raise ValueError('Bộ thông số không hợp lệ')
    result = dict(DEFAULTS)
    for key, default in DEFAULTS.items():
        value = values.get(key, default)
        if key in TRIM_FIELDS:
            valid = valid_trim_seconds(value)
            if valid:
                value = round(value, 6)
        elif isinstance(default, bool):
            valid = isinstance(value, bool)
        elif isinstance(default, (int, float)):
            valid = isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)
        else:
            valid = isinstance(value, str)
        if not valid:
            raise ValueError('Thông số không hợp lệ: ' + key)
        result[key] = value
    for key, choices in (('canvas', CANVAS_CHOICES), ('src_mode', SRC_MODES), ('trim_mode', TRIM_CHOICES),
                         ('encoder', ENC_LABELS), ('speed', SPEED_LABELS)):
        if result[key] not in choices:
            raise ValueError('Giá trị không hỗ trợ: ' + key)
    if any(not re.fullmatch(r'#[0-9a-fA-F]{6}', result[k]) for k in ('key_color', 'fx2_key_color')):
        raise ValueError('Màu key không hợp lệ')
    for key, value in result.items():
        if key.endswith('_scale'):
            limits = (100 if key == 'bg_scale' else 10, 300)
        elif key.endswith(('_cx', '_cy')):
            limits = (-50, 150)
        elif key.endswith(('_ox', '_oy', '_opacity')) or key in ('tolerance', 'softness', 'fx2_tolerance', 'fx2_softness'):
            limits = (0, 100)
        else:
            limits = {'bg_blur': (0, 60), 'choke': (0, 5), 'feather': (0, 10), 'workers': (1, 8), 'fx2_choke': (0, 5), 'fx2_feather': (0, 10)}.get(key)
        if limits and not limits[0] <= value <= limits[1]:
            raise ValueError('Thông số ngoài giới hạn: ' + key)
    return result


def load_presets():
    if not os.path.exists(PRESETS_PATH):
        return {}
    with open(PRESETS_PATH, 'r', encoding='utf-8') as f:
        data = json.load(f)
    if not isinstance(data, dict) or data.get('version') != 1 or not isinstance(data.get('presets'), dict):
        raise ValueError('Định dạng file bộ thông số không hợp lệ')
    return {name: validate_preset(values) for name, values in data['presets'].items()}


def write_presets(presets):
    """Replace atomically: a failed save must not destroy the existing library."""
    payload = {'version': 1, 'presets': {name: validate_preset(v) for name, v in presets.items()}}
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=os.path.dirname(PRESETS_PATH),
                                         prefix='.overlay_presets_', suffix='.tmp', delete=False) as f:
            temporary = f.name
            json.dump(payload, f, ensure_ascii=False, indent=2, allow_nan=False)
            f.flush()
            os.fsync(f.fileno())
        os.replace(temporary, PRESETS_PATH)
    finally:
        if temporary and os.path.exists(temporary):
            os.remove(temporary)


def save_config(cfg):
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=os.path.dirname(CONFIG_PATH),
                                         prefix='.overlay_config_', suffix='.tmp', delete=False) as f:
            temporary = f.name
            json.dump(cfg, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(temporary, CONFIG_PATH)
        return True
    except Exception:
        return False
    finally:
        if temporary and os.path.exists(temporary):
            os.remove(temporary)


# ----------------------------------------------------------------------------
# Tiện ích file / probe
# ----------------------------------------------------------------------------
def natural_key(s):
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r'(\d+)', s)]


def list_videos(folder):
    if not folder or not os.path.isdir(folder):
        return []
    fs = [os.path.join(folder, f) for f in os.listdir(folder)
          if f.lower().endswith(VIDEO_EXT) and os.path.isfile(os.path.join(folder, f))]
    return sorted(fs, key=lambda x: natural_key(os.path.basename(x)))


_probe_cache = {}


def probe(path):
    """dict: dur (giây), fps_str (vd '30000/1001'), w, h"""
    if path in _probe_cache:
        return _probe_cache[path]
    info = dict(dur=0.0, fps_str='30', w=0, h=0, codec='', pix_fmt='', rotation=0, sar='1:1')
    try:
        cmd = [FFPROBE, '-v', 'error', '-select_streams', 'v:0',
               '-show_entries', 'stream=width,height,r_frame_rate,duration,codec_name,pix_fmt,sample_aspect_ratio:'
                                'stream_tags=rotate:stream_side_data=rotation:format=duration',
               '-of', 'json', path]
        out = subprocess.run(cmd, capture_output=True, text=True, encoding='utf-8',
                             errors='replace', creationflags=NOWIN).stdout
        d = json.loads(out)
        st = (d.get('streams') or [{}])[0]
        fr = st.get('r_frame_rate', '30/1')
        n, _, dn = fr.partition('/')
        if float(n) > 0 and float(dn or 1) > 0:
            info['fps_str'] = fr
        info['w'], info['h'] = int(st.get('width') or 0), int(st.get('height') or 0)
        info['codec'] = st.get('codec_name', '')
        info['pix_fmt'] = st.get('pix_fmt', '')
        info['sar'] = st.get('sample_aspect_ratio') or '1:1'
        info['rotation'] = float(st.get('tags', {}).get('rotate', 0))
        for side_data in st.get('side_data_list', []):
            if 'rotation' in side_data:
                info['rotation'] = float(side_data['rotation'])
        info['dur'] = float(d.get('format', {}).get('duration') or st.get('duration') or 0)
        if st.get('duration') not in (None, 'N/A'):
            info['video_dur'] = float(st['duration'])
    except Exception:
        pass
    _probe_cache[path] = info
    return info


def source_range(mode, info, trim_start=0., trim_end=0.):
    """Start on the source timeline and duration on the output timeline, in seconds."""
    duration = info['dur']
    if mode == TRIM_OFF or (mode == TRIM_CUSTOM and not (trim_start or trim_end)):
        return 0., duration
    # Ignore audio padding when deciding whether any source frames remain.
    duration = info.get('video_dur') or duration
    if mode == TRIM_DROP:
        return TRIM_SECONDS, max(0., duration - TRIM_SECONDS)
    if mode == TRIM_CUSTOM:
        # FFmpeg timestamps use microseconds. Avoid a spurious tiny output at equality.
        return trim_start, max(0., round(duration - trim_start - trim_end, 6))
    return 0., min(TRIM_SECONDS, duration)


def clip_range(p, info):
    return source_range(p['trim_mode'], info, p.get('trim_start', 0.), p.get('trim_end', 0.))


def source_input(path, start):
    # Input seeking trims both image and sound. Background and effects start at zero.
    return (['-ss', f'{start:.6f}'] if start else []) + ['-i', path]


def parse_canvas(s):
    m = re.search(r'(\d+)\s*[xX×]\s*(\d+)', s)
    w, h = (int(m.group(1)), int(m.group(2))) if m else (1920, 1080)
    return w - w % 2, h - h % 2


def hex_to_rgb(h):
    h = h.lstrip('#')
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))


def dominant(rgb):
    r, g, b = rgb
    if g >= r and g >= b:
        return 'green'
    if b >= r and b >= g:
        return 'blue'
    return None


def _even(v):
    v = int(round(v))
    return max(2, v - v % 2)


def clamp(v, lo, hi):
    return max(lo, min(hi, v))


def render_duration(seconds):
    seconds = max(0, int(seconds))
    return f'{seconds//3600:02d}:{seconds//60%60:02d}:{seconds%60:02d}'


def render_clock_text(instant):
    # This installation's user-facing timezone is Asia/Saigon (UTC+7).
    return instant.astimezone(timezone(timedelta(hours=7))).strftime('%d/%m %H:%M:%S')


class RenderTiming:
    """Duration-weighted progress; skipped/failed work must not fake throughput."""
    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.started = clock()
        self.ended = None
        self.ended_wall = None
        self.stopped = False
        self.error = False
        self.ready = False
        self.items = {}
        self.samples = deque()
        self.last_progress = self.started
        self.lock = threading.Lock()

    def register(self, key, duration, skipped=False):
        with self.lock:
            self.items[key] = dict(duration=max(.1, float(duration)), fraction=0.,
                                   state='skipped' if skipped else 'waiting')

    def prepared(self):
        with self.lock:
            self.ready = True
            self.samples.clear()

    def activate(self, key, duration):
        with self.lock:
            item = self.items[key]
            duration = max(.1, float(duration))
            if item['state'] == 'skipped' or item['duration'] != duration:
                item.update(duration=duration, fraction=0., state='waiting')
                self.samples.clear()

    def update(self, key, fraction):
        with self.lock:
            item = self.items[key]
            fraction = clamp(float(fraction), 0, .995)
            if fraction < item['fraction']:
                self.samples.clear()  # A retry starts from zero; old work was lost.
            if fraction > item['fraction']:
                self.last_progress = self.clock()
            item.update(fraction=fraction, state='running')

    def settle(self, key, success):
        with self.lock:
            item = self.items[key]
            item['state'] = 'done' if success else 'failed'
            if success:
                item['fraction'] = 1.
                self.last_progress = self.clock()

    def skip(self, key):
        with self.lock:
            if self.items[key]['fraction'] > 0:
                self.samples.clear()
            self.items[key].update(state='skipped', fraction=0.)

    def finish(self, stopped=False, error=False):
        with self.lock:
            self.ended = self.clock()
            self.ended_wall = datetime.now(timezone.utc)
            self.stopped = stopped
            self.error = error

    def snapshot(self):
        with self.lock:
            now = self.ended if self.ended is not None else self.clock()
            work = [v for v in self.items.values() if v['state'] != 'skipped']
            total = sum(v['duration'] for v in work)
            processed = sum(v['duration'] * v['fraction'] for v in work)
            remaining = sum(v['duration'] * (1-v['fraction']) for v in work
                            if v['state'] in ('waiting', 'running'))
            completed = sum(v['duration'] if v['state'] in ('done', 'failed')
                            else v['duration']*v['fraction'] for v in work)
            if self.ready and self.ended is None:
                if not self.samples or now-self.samples[-1][0] >= .2:
                    self.samples.append((now, processed))
                while len(self.samples) > 2 and self.samples[1][0] < now-12:
                    self.samples.popleft()
            eta = None
            if self.ready and len(self.samples) >= 2 and now-self.last_progress < 12:
                elapsed = now-self.samples[0][0]
                delta = processed-self.samples[0][1]
                if elapsed >= 2 and delta > .1 and remaining > 0:
                    eta = remaining/(delta/elapsed)
            pending = sum(v['state'] in ('waiting', 'running') for v in work)
            finalizing = bool(pending) and all(v['state']=='running' and v['fraction'] >= .99
                for v in work if v['state'] in ('waiting', 'running'))
            done = sum(v['state'] in ('done', 'failed', 'skipped') for v in self.items.values())
            return dict(elapsed=now-self.started, eta=eta, ready=self.ready,
                        percent=clamp(completed/total*100, 0, 100) if total else (100 if self.ready else 0),
                        done=done, count=len(self.items), pending=pending, finalizing=finalizing,
                        skipped=sum(v['state']=='skipped' for v in self.items.values()),
                        failed=max(int(self.error), sum(v['state']=='failed' for v in self.items.values())),
                        ended=self.ended_wall, stopped=self.stopped)


# ----------------------------------------------------------------------------
# Hình học layer (dùng cho khung viền khi kéo trong màn hình xem trước)
# ----------------------------------------------------------------------------
def src_size(p, W, H, dim):
    w, h = dim
    k = max(0.05, p['src_scale'] / 100.0)
    bw, bh = W * k, H * k
    fill = p['src_mode'].startswith('Phủ')
    s = (max if fill else min)(bw / w, bh / h)
    return w * s, h * s


def bg_size(p, W, H, dim):
    w, h = dim
    k = max(1.0, p['bg_scale'] / 100.0)
    s = max(W * k / w, H * k / h)
    return w * s, h * s


def layer_box(p, layer, W, H, dim):
    """(x0, y0, x1, y1) theo pixel của khung xem trước; None nếu chưa biết kích thước."""
    if not dim or not dim[0] or not dim[1]:
        return None
    if layer == 'src':
        sw, sh = src_size(p, W, H, dim)
        cx, cy = W * p['src_cx'] / 100.0, H * p['src_cy'] / 100.0
        return cx - sw / 2, cy - sh / 2, cx + sw / 2, cy + sh / 2
    if layer == 'bg':
        sw, sh = bg_size(p, W, H, dim)
        x0 = -(sw - W) * p['bg_ox'] / 100.0
        y0 = -(sh - H) * p['bg_oy'] / 100.0
        return x0, y0, x0 + sw, y0 + sh
    return None


# ----------------------------------------------------------------------------
# Dựng filter graph (dùng chung cho xem trước và render => thấy sao ra vậy)
# ----------------------------------------------------------------------------
def fx_width(p, W):
    return _even(W * p['fx_scale'] / 100.0)


def background_blur_sigma(p, width):
    """Blur is specified in output pixels; scale equally for preview."""
    output_width, _ = parse_canvas(p['canvas'])
    return clamp(float(p.get('bg_blur', 0)), 0, 60) * width / output_width


def base_fragment(p, W, H, fps=None, out_lbl='base'):
    """[0:v] = nền, [1:v] = video nguồn  ->  [base]"""
    bgo = p['bg_opacity'] / 100.0
    so = p['src_opacity'] / 100.0
    fill = p['src_mode'].startswith('Phủ')

    # NỀN: phóng theo kiểu "cover" x zoom, rồi cắt đúng khung theo độ lệch
    bk = max(1.0, p['bg_scale'] / 100.0)
    rate = f'fps={fps},' if fps else ''
    bg = (f"[0:v]setpts=PTS-STARTPTS,{rate}scale={_even(W * bk)}:{_even(H * bk)}:force_original_aspect_ratio=increase:"
          f"force_divisible_by=2:flags=fast_bilinear,"
          f"crop={W}:{H}:(iw-ow)*{p['bg_ox'] / 100.0:.4f}:(ih-oh)*{p['bg_oy'] / 100.0:.4f},setsar=1")
    sigma = background_blur_sigma(p, W)
    if sigma > 0:
        reduction = min(4, max(1, int(sigma / 3))) if p.get('speed') == 'Nhanh nhất' else 1
        if reduction > 1:
            bw, bh = _even(W / reduction), _even(H / reduction)
            bg += (f",scale={bw}:{bh}:flags=bilinear,format=gbrp,"
                   f"gblur=sigma={sigma * bw / W:.5f}:sigmaV={sigma * bh / H:.5f}:steps=3,"
                   f"scale={W}:{H}:flags=bilinear")
        else:
            bg += f",format=gbrp,gblur=sigma={sigma:.5f}:steps=3"
    if bgo < 0.999:  # trộn với đen = giảm độ mờ nền
        bg += (f",format=yuv420p,lutyuv=y=val*{bgo:.3f}:"
               f"u=128+(val-128)*{bgo:.3f}:v=128+(val-128)*{bgo:.3f}")
    bg += "[b]"

    # VIDEO NGUỒN: vừa/phủ trong hộp (khung x kích thước%), đặt tâm theo X/Y
    k = max(0.05, p['src_scale'] / 100.0)
    mode = 'increase' if fill else 'decrease'
    src = (f"[1:v]setpts=PTS-STARTPTS,{rate}scale={_even(W * k)}:{_even(H * k)}:force_original_aspect_ratio={mode}:"
           f"force_divisible_by=2:flags=fast_bilinear,setsar=1")
    if so < 0.999:
        src += f",format=rgba,colorchannelmixer=aa={so:.3f}"
    src += "[s]"

    scx, scy = p['src_cx'] / 100.0, p['src_cy'] / 100.0
    return (f"{bg};{src};[b][s]overlay=x=W*({scx:.4f})-w/2:y=H*({scy:.4f})-h/2[{out_lbl}]")


_screen_cache = {}
_screen_lock = threading.Lock()
_screen_jobs = {}


def screen_color(path):
    """Robust dominant green from several frames; cache by file modification."""
    if not path:
        return None
    stat = os.stat(path)
    cache_key = (path, stat.st_mtime_ns, stat.st_size)
    with _screen_lock:
        file_lock = _screen_jobs.setdefault(cache_key, threading.Lock())
    with file_lock:
        if cache_key in _screen_cache:
            return _screen_cache[cache_key]
        buckets = {}
        duration = probe(path)['dur']
        for t in (0.5, 3.0, 8.0):
            cmd = _pv_base() + ['-ss', str(min(t, max(0, duration-0.1))), '-i', path,
                    '-frames:v', '1', '-vf', 'format=gbrap,scale=160:90', '-pix_fmt', 'rgb24', '-f', 'rawvideo', '-']
            result = subprocess.run(cmd, capture_output=True, creationflags=NOWIN, timeout=20)
            data = result.stdout
            for i in range(0, len(data)-2, 3):
                r, g, b = data[i:i+3]
                if g > max(r,b) + 25 and g > max(r,b) * 1.25:
                    buckets.setdefault((r//8,g//8,b//8), []).append((r,g,b))
        color = None
        if buckets:
            samples = max(buckets.values(), key=len)
            if len(samples) >= 30:
                color = '#%02X%02X%02X' % tuple(int(statistics.median(v[c] for v in samples)) for c in range(3))
        _screen_cache[cache_key] = color
        return color


def effect_params(p, path):
    p = dict(p)
    if p.get('auto_key', True) and path:
        color = screen_color(path)
        if color:
            p['key_color'] = color
        else:
            p['_no_screen'] = True
    return p


def fx_fragment_exact(p, W, in_lbl, out_lbl, rgba_out=False):
    """Solve C = alpha*F + (1-alpha)*screen, keeping opaque colors intact.

    Screen-channel excess estimates coverage; neutral colors remain opaque.
    Unlike global despill, screen subtraction only affects partial coverage.
    """
    ew = fx_width(p, W)
    rgb = hex_to_rgb(p['key_color'])
    preview_scale = f',scale={min(ew, 480)}:-2:flags=bicubic' if p.get('_playback') else ''
    if p.get('_no_screen'):
        chain = f"[{in_lbl}]setpts=PTS-STARTPTS,format=rgba"
    else:
        # Neutral and non-screen-colored pixels stay opaque. This avoids
        # misinterpreting gray/black artwork as translucent magenta.
        dominant_index = max(range(3), key=lambda i: rgb[i])
        channels = ('r', 'g', 'b')
        dc = channels[dominant_index]
        ratios = [f"({dc}(X,Y)-{channels[i]}(X,Y))/{max(1,rgb[dominant_index]-rgb[i])}"
                  for i in range(3) if i != dominant_index]
        coverage = f"1-min({ratios[0]},{ratios[1]})"
        noise = p['tolerance'] / 1000.0
        a = f"pow(clip(({coverage}-{noise})/{1-noise},0,1),{1+p['softness']/500.0})"
        chain = f"[{in_lbl}]setpts=PTS-STARTPTS,format=gbrap{preview_scale},geq=r='r(X,Y)':g='g(X,Y)':b='b(X,Y)':a='255*({a})'"
        if p['spill']:
            expressions = []
            for c,k in zip(('r','g','b'),rgb):
                expressions.append(f"{c}='if(gte(alpha(X,Y),254),{c}(X,Y),clip(({c}(X,Y)-(1-alpha(X,Y)/255)*{k})/max(alpha(X,Y)/255,0.003922),0,255))'")
            chain += ',geq=' + ':'.join(expressions) + ":a='alpha(X,Y)'"
    choke, feather = int(p['choke']), int(p['feather'])
    if choke > 0 or feather > 0:
        matte = 'alphaextract' + ',erosion' * choke
        if feather > 0:
            matte += f",gblur=sigma={feather / 2:.2f}"
        chain += f",split[ka][kb];[ka]{matte}[km];[kb][km]alphamerge"
    chain += f",format=rgba,scale={ew}:-2:flags=bicubic"
    if p['fx_opacity'] < 100:
        chain += f",colorchannelmixer=aa={p['fx_opacity'] / 100.0:.3f}"
    return chain + f"[{out_lbl}]"


KEY_CACHE_DIR = os.path.join(tempfile.gettempdir(), 'batch_overlay_tool', 'key_lut_v2')
_lut_locks = {}
_lut_lock_guard = threading.Lock()


def key_lut_files(p):
    """Cache the same screen-subtraction formula as 16-bit, interpolated tables.

    RGB is stored premultiplied so interpolation preserves faint particles.
    FFmpeg unpremultiplies it before the existing alpha/resize/opacity path.
    Only Python's standard library and FFmpeg are needed.
    """
    rgb = hex_to_rgb(p['key_color'])
    signature = json.dumps([2, rgb, p['tolerance'], p['softness'], bool(p['spill']), 65])
    digest = hashlib.sha256(signature.encode()).hexdigest()[:24]
    with _lut_lock_guard:
        lock = _lut_locks.setdefault(digest, threading.Lock())
    with lock:
        os.makedirs(KEY_CACHE_DIR, exist_ok=True)
        paths = [os.path.join(KEY_CACHE_DIR, digest + suffix) for suffix in ('_rgb.cube', '_alpha.cube')]
        if all(os.path.isfile(f) for f in paths):
            return paths
        temporary = []
        handles = []
        try:
            for _ in paths:
                f = tempfile.NamedTemporaryFile(mode='w', encoding='ascii', dir=KEY_CACHE_DIR,
                                                prefix=digest, suffix='.tmp', delete=False)
                handles.append(f)
                temporary.append(f.name)
                f.write('LUT_3D_SIZE 65\n')
            dc = max(range(3), key=lambda i: rgb[i])
            others = [i for i in range(3) if i != dc]
            noise, power = p['tolerance'] / 1000.0, 1 + p['softness'] / 500.0
            for blue in range(65):
                color_rows, alpha_rows = [], []
                for green in range(65):
                    for red in range(65):
                        c = (red * 255 / 64, green * 255 / 64, blue * 255 / 64)
                        coverage = 1 - min((c[dc]-c[i]) / max(1, rgb[dc]-rgb[i]) for i in others)
                        alpha = clamp((coverage-noise)/(1-noise), 0, 1) ** power
                        if p['spill']:
                            corrected = [clamp((c[i]-(1-alpha)*rgb[i])/255, 0, alpha) for i in range(3)]
                        else:
                            corrected = [v/255*alpha for v in c]
                        color_rows.append(' '.join(f'{v:.7f}' for v in corrected) + '\n')
                        alpha_rows.append(f'{alpha:.7f} {alpha:.7f} {alpha:.7f}\n')
                handles[0].writelines(color_rows)
                handles[1].writelines(alpha_rows)
            for f in handles:
                f.close()
            for tmp, dest in zip(temporary, paths):
                os.replace(tmp, dest)
        finally:
            for f in handles:
                f.close()
            for tmp in temporary:
                if os.path.exists(tmp):
                    os.remove(tmp)
        return paths


def filter_file_path(path):
    # FFmpeg filter quoting is separate from shell quoting; argv never uses shell=True.
    return "'" + path.replace('\\', '/').replace(':', '\\:').replace("'", "'\\''") + "'"


def fx_fragment(p, W, in_lbl, out_lbl, rgba_out=False):
    if p.get('_key_exact') or p.get('speed') == 'Chính xác (chậm)' or p.get('_no_screen'):
        return fx_fragment_exact(p, W, in_lbl, out_lbl, rgba_out)
    try:
        color, alpha = key_lut_files(p)
    except (OSError, ValueError):
        return fx_fragment_exact(p, W, in_lbl, out_lbl, rgba_out)
    tag = re.sub(r'\W', '', out_lbl) + '_lut'
    ci, mi, co, mo = [tag + suffix for suffix in ('ci', 'mi', 'co', 'mo')]
    pre = f',scale={min(fx_width(p, W), 480)}:-2:flags=bicubic' if p.get('_playback') else ''
    chain = (f'[{in_lbl}]setpts=PTS-STARTPTS,format=gbrp{pre},format=gbrp16le,split[{ci}][{mi}];'
             f'[{ci}]lut3d=file={filter_file_path(color)}:interp=tetrahedral[{co}];'
             f'[{mi}]lut3d=file={filter_file_path(alpha)}:interp=tetrahedral,extractplanes=r[{mo}];'
             f'[{co}][{mo}]alphamerge,format=gbrap16le,unpremultiply=inplace=1,format=rgba')
    choke, feather = int(p['choke']), int(p['feather'])
    if choke > 0 or feather > 0:
        matte = 'alphaextract' + ',erosion' * choke
        if feather:
            matte += f',gblur=sigma={feather/2:.2f}'
        chain += f',split[{tag}a][{tag}b];[{tag}a]{matte}[{tag}m];[{tag}b][{tag}m]alphamerge'
    chain += f",scale={fx_width(p, W)}:-2:flags=bicubic"
    if p['fx_opacity'] < 100:
        chain += f",colorchannelmixer=aa={p['fx_opacity']/100:.3f}"
    return chain + f'[{out_lbl}]'


def second_effect(p):
    return p.get('fx2_path', '').strip() if p.get('fx2_enabled') and p.get('fx2_opacity', 100) > 0 else ''


def second_params(p):
    q = dict(p)
    q.pop('_no_screen', None)
    for name in ('scale', 'cx', 'cy', 'opacity'):
        q['fx_' + name] = p.get('fx2_' + name, DEFAULTS['fx2_' + name])
    for name in ('auto_key', 'key_color', 'tolerance', 'softness', 'choke', 'feather', 'spill'):
        q[name] = p.get('fx2_' + name, DEFAULTS['fx2_' + name])
    return q


def build_filter(p, W, H, fps=None, with_fx=True):
    s = base_fragment(p, W, H, fps)
    if with_fx and p['fx_opacity'] > 0:
        cx, cy = p['fx_cx'] / 100.0, p['fx_cy'] / 100.0
        if p.get('_cached_fx'):
            s += ';[2:v]setpts=PTS-STARTPTS,format=rgba[fx]'
        elif fps:
            s += f';[2:v]fps={fps}[fxrate]'
        if not p.get('_cached_fx'):
            s += ";" + fx_fragment(p, W, "fxrate" if fps else "2:v", "fx")
        s += f";[base][fx]overlay=x=W*({cx:.4f})-w/2:y=H*({cy:.4f})-h/2[v]"
    else:
        s += ";[base]null[v]"
    path2 = second_effect(p)
    if path2:
        q = effect_params(second_params(p), path2)
        s = s.rsplit('[v]', 1)[0] + '[before_fx2]'
        label = '3:v' if with_fx else '2:v'
        if fps:
            s += f';[{label}]fps={fps}[fx2rate]'
            label = 'fx2rate'
        fragment = fx_fragment(q, W, label, 'fx2')
        # Exact-key morphology uses local labels: keep them unique per effect.
        for local in ('ka', 'kb', 'km'):
            fragment = fragment.replace('[' + local + ']', '[fx2_' + local + ']')
        s += ';' + fragment
        s += (f";[before_fx2][fx2]overlay=x=W*({q['fx_cx']/100:.4f})-w/2:"
              f"y=H*({q['fx_cy']/100:.4f})-h/2[v]")
    return s


def encoder_args(enc, speed):
    fast = (speed == 'fast')
    if enc == 'nvenc':
        return ['-c:v', 'h264_nvenc', '-preset', 'p1' if fast else 'p4',
                '-rc', 'vbr', '-cq', '27' if fast else '22', '-b:v', '0',
                '-pix_fmt', 'yuv420p']
    if enc == 'qsv':
        return ['-c:v', 'h264_qsv', '-preset', 'veryfast' if fast else 'medium',
                '-global_quality', '27' if fast else '22', '-pix_fmt', 'nv12']
    if enc == 'amf':
        q = '27' if fast else '22'
        return ['-c:v', 'h264_amf', '-quality', 'speed' if fast else 'balanced',
                '-rc', 'cqp', '-qp_i', q, '-qp_p', q, '-pix_fmt', 'yuv420p']
    return ['-c:v', 'libx264', '-preset', 'ultrafast' if fast else 'veryfast',
            '-crf', '25' if fast else '21', '-pix_fmt', 'yuv420p']


def machine_resources():
    cpus = max(1, os.cpu_count() or 1)
    available = 4 * 1024 ** 3
    try:
        if os.name == 'nt':
            import ctypes
            class MemoryStatus(ctypes.Structure):
                _fields_ = [('length', ctypes.c_ulong), ('load', ctypes.c_ulong)] + [
                    (name, ctypes.c_ulonglong) for name in ('total', 'available', 'page_total',
                    'page_available', 'virtual_total', 'virtual_available', 'extended')]
            status = MemoryStatus()
            status.length = ctypes.sizeof(status)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
                available = status.available
        else:
            available = os.sysconf('SC_AVPHYS_PAGES') * os.sysconf('SC_PAGE_SIZE')
    except (AttributeError, OSError, ValueError):
        pass
    return dict(cpus=cpus, available=available)


def run_limited_jobs(items, work, limit, stop_event, on_active=lambda count: None):
    """Only submit jobs with a free slot; reductions drain without killing work."""
    pending = iter(items)
    exhausted = False
    futures = set()
    with ThreadPoolExecutor(max_workers=8) as pool:
        try:
            while futures or not exhausted:
                cap = max(1, min(8, int(limit())))
                while not stop_event.is_set() and not exhausted and len(futures) < cap:
                    try:
                        item = next(pending)
                    except StopIteration:
                        exhausted = True
                        break
                    futures.add(pool.submit(work, item))
                    on_active(len(futures))
                if stop_event.is_set():
                    exhausted = True
                if futures:
                    done, futures = wait(futures, timeout=.2, return_when=FIRST_COMPLETED)
                    for future in done:
                        future.result()
                    if done:
                        on_active(len(futures))
        finally:
            on_active(0)


def render_plan(p, enc, resources=None):
    """Conservative shared CPU/RAM budgets, including three input decoders."""
    r = resources or machine_resources()
    budget = max(1, r['cpus'] - (2 if r['cpus'] >= 8 else 1))
    width, height = parse_canvas(p['canvas'])
    pixels = width * height
    zoom = max(p['bg_scale'], p['src_scale'], p['fx_scale'], p.get('fx2_scale', 100) if second_effect(p) else 100) / 100
    job_memory = max(768 * 1024 ** 2, pixels * 96 * max(1, zoom ** 2))
    memory_cap = max(1, int(r['available'] * .6 / job_memory))
    if p.get('auto_resources', True):
        workers = 2 if (budget >= (8 if enc == 'cpu' else 6)
                        and pixels <= 1920 * 1080 and r['available'] >= 6*1024**3) else 1
        if (enc == 'nvenc' and p.get('bg_proxy', True) and p.get('gpu_processing', True)
                and p.get('speed') == 'Nhanh nhất' and budget >= 20
                and r['available'] >= 12*1024**3 and pixels <= 1920*1080):
            ceiling = 6 if pixels <= 1280*720 and not second_effect(p) else 4
            workers = min(ceiling, budget // 4)
    else:
        workers = max(1, min(8, int(p['workers'])))
    # Auto-tuning may reduce concurrency, never exceed the user's explicit cap.
    workers = min(workers, max(1, min(8, int(p['workers']))), memory_cap, budget)
    per_job = max(1, budget // workers)
    return dict(workers=workers, filter_threads=min(8, per_job),
                decoder_threads=max(1, min(4, per_job // 3)),
                encoder_threads=per_job, cpus=r['cpus'],
                available_gb=round(r['available']/1024**3, 1))


def build_cmd(p, bg, src, fx, out, enc, speed, info, hw):
    p = effect_params(p, fx)
    start, duration = clip_range(p, info)
    W, H = parse_canvas(p['canvas'])
    plan = p.get('_render_plan') or render_plan(p, enc)
    ha = ['-hwaccel', 'auto'] if hw else []
    cmd = [FFMPEG, '-y', '-hide_banner', '-loglevel', 'error', '-nostats', '-nostdin',
           '-progress', 'pipe:1', '-filter_complex_threads', str(plan['filter_threads'])]
    decode = ['-threads', str(plan['decoder_threads'])]
    cmd += ha + decode + ['-stream_loop', '-1', '-i', bg]
    cmd += ha + decode + source_input(src, start)
    if fx:
        cmd += ([] if p.get('_cached_fx') else ha) + decode + ['-stream_loop', '-1', '-i', p.get('_cached_fx') or fx]
    if second_effect(p):
        cmd += ha + decode + ['-stream_loop', '-1', '-i', second_effect(p)]
    cmd += ['-filter_complex', build_filter(p, W, H, info['fps_str'], bool(fx)),
            '-map', '[v]', '-map', '1:a?']
    cmd += encoder_args(enc, speed)
    cmd += ['-threads', str(plan['encoder_threads'])]
    cmd += ['-c:a', 'aac', '-b:a', '192k', '-t', f'{duration:.6f}',
            '-movflags', '+faststart', '-f', 'mp4', out]
    return cmd


EFFECT_CACHE = os.path.join(os.environ.get('LOCALAPPDATA', tempfile.gettempdir()),
                            'BatchOverlayTool', 'cache', 'effects_rgba_v1')
_effect_cache_guard = threading.Lock()
_effect_cache_locks = {}


def effect_cache_plan(p, fx, fps):
    """Cache the exact keyed, scaled RGBA frames with a lossless alpha codec."""
    q = effect_params(p, fx)
    width, _ = parse_canvas(p['canvas'])
    graph = f'[0:v]fps={fps}[rate];' + fx_fragment(q, width, 'rate', 'fx')
    stat = os.stat(fx)
    signature = json.dumps([1, os.path.abspath(fx), stat.st_size, stat.st_mtime_ns,
                            fps, graph], ensure_ascii=True)
    digest = hashlib.sha256(signature.encode()).hexdigest()
    return os.path.join(EFFECT_CACHE, digest + '.mov'), graph


def choose_hwdecode(p, paths, requested, resources=None):
    if not requested or not p.get('auto_resources', True):
        return requested
    r = resources or machine_resources()
    # CPU filters require downloaded GPU frames. For ordinary H.264 at <=1080p,
    # a sufficiently large CPU usually avoids that transfer cost. Keep GPU
    # decoding for weak CPUs, larger inputs and heavier codecs.
    if r['cpus'] < 8:
        return True
    for path in paths:
        if path:
            info = probe(path)
            if (info['w']*info['h'] > 1920*1080
                    or info.get('codec') in ('hevc', 'av1', 'vp9')):
                return True
    return False


def _gpu_even(value):
    value = int(round(value))
    return max(2, value - value % 2)


def _gpu_dimension(value):
    if isinstance(value, dict):
        return int(value['w']), int(value['h'])
    return int(value[0]), int(value[1])


def _gpu_fit(native, box, cover):
    # Match ff_scale_adjust_dimensions: first round aspect-ratio estimates to
    # integer pixels, then apply force_divisible_by. Scaling and immediately
    # truncating to even would be two pixels too short in common cases.
    width = math.floor(box[1]*native[0]/native[1]+.5)
    height = math.floor(box[0]*native[1]/native[0]+.5)
    choose = max if cover else min
    rounding = math.ceil if cover else math.floor
    return (max(2,int(rounding(choose(width,box[0])/2))*2),
            max(2,int(rounding(choose(height,box[1])/2))*2))


def _gpu_float(value):
    value = float(value)
    if not math.isfinite(value):
        raise ValueError('GPU shader constants must be finite')
    return f'{value:.10f}f'


def _gpu_weights(sigma):
    if sigma <= 0:
        return [1.]
    radius = max(1, int(math.ceil(3*sigma)))
    weights = [math.exp(-x*x/(2*sigma*sigma)) for x in range(-radius, radius+1)]
    total = sum(weights)
    return [w/total for w in weights]


def _gpu_filter_path(path):
    return "'" + str(path).replace('\\', '/').replace(':', '\\:').replace("'", "'\\''") + "'"


def gpu_effect_shader(p, W, H, dim, suffix=''):
    source = ''
    fw,fh = _gpu_dimension(dim)
    if min(fw,fh)<=0:
        raise ValueError('Unknown effect dimensions')
    fx_w = _gpu_even(W*p['fx_scale']/100)
    fx_h = max(2,int(math.floor(fh*fx_w/fw/2+.5))*2)
    fx_x = int(W*p['fx_cx']/100-fx_w/2)//2*2
    fx_y = int(H*p['fx_cy']/100-fx_h/2)//2*2
    key_text = p['key_color'].lstrip('#')
    key = tuple(int(key_text[i:i+2],16)/255 for i in (0,2,4))
    dc=max(range(3),key=lambda i:key[i]);other=[i for i in range(3) if i!=dc]
    fx_constants = {
        'FX_W':fx_w,'FX_H':fx_h,'FX_X':fx_x,'FX_Y':fx_y,'FX_OPACITY':p['fx_opacity']/100,
        'KEY_NOISE':p['tolerance']/1000,'KEY_POWER':1+p['softness']/500,
        'FX_FILTER_X':max(1,fw/fx_w),'FX_FILTER_Y':max(1,fh/fx_h),
    }
    source+='\n'.join(f'#define {k} {_gpu_float(v)}' for k,v in fx_constants.items())+'\n'
    source+=f'#define KEY_DOMINANT {dc}\n#define KEY_OTHER1 {other[0]}\n#define KEY_OTHER2 {other[1]}\n'
    source+=f'#define FX_TAPS_X {int(math.ceil(2*max(1,fw/fx_w)))}\n#define FX_TAPS_Y {int(math.ceil(2*max(1,fh/fx_h)))}\n'
    source+='__constant float3 KEY_RGB=(float3)('+','.join(_gpu_float(v) for v in key)+');\n'
    no_screen = 1 if p.get('_no_screen') else 0
    spill = 1 if p['spill'] else 0
    source+=f'#define NO_SCREEN {no_screen}\n#define REMOVE_SPILL {spill}\n'
    source+=r'''
    __kernel void gpu_key(__write_only image2d_t dst, uint index, __read_only image2d_t original) {
        int2 xy=(int2)(get_global_id(0),get_global_id(1));
        float4 color=read_imagef(original,GPU_NEAREST,xy);
        if(NO_SCREEN) {
    write_imagef(dst,xy,(float4)(color.xyz*color.w,color.w));
    return;
        }
        float ratio1=(color[KEY_DOMINANT]-color[KEY_OTHER1])/max(1.0f/255.0f,KEY_RGB[KEY_DOMINANT]-KEY_RGB[KEY_OTHER1]);
        float ratio2=(color[KEY_DOMINANT]-color[KEY_OTHER2])/max(1.0f/255.0f,KEY_RGB[KEY_DOMINANT]-KEY_RGB[KEY_OTHER2]);
        float coverage=1.0f-min(ratio1,ratio2);
        float alpha=pow(clamp((coverage-KEY_NOISE)/(1.0f-KEY_NOISE),0.0f,1.0f),KEY_POWER);
        float3 premult=color.xyz*alpha;
        if(REMOVE_SPILL && alpha<254.0f/255.0f)
    premult=clamp(color.xyz-(1.0f-alpha)*KEY_RGB,0.0f,alpha);
        write_imagef(dst,xy,(float4)(premult*color.w,alpha*color.w));
    }

    float4 gpu_sample_effect(__read_only image2d_t effect,float2 output) {
        float2 position=(output-(float2)(FX_X,FX_Y));
        if(position.x<0.0f || position.y<0.0f || position.x>=FX_W || position.y>=FX_H)return (float4)(0.0f);
        float2 coord=position*(float2)(get_image_width(effect)/FX_W,get_image_height(effect)/FX_H)-0.5f;
        int2 base=convert_int2(floor(coord));
        float4 value=0.0f;
        float total=0.0f;
        for(int yy=-FX_TAPS_Y+1;yy<=FX_TAPS_Y;yy++) {
    float wy=gpu_cubic(((float)(base.y+yy)-coord.y)/FX_FILTER_Y);
    for(int xx=-FX_TAPS_X+1;xx<=FX_TAPS_X;xx++) {
        float weight=wy*gpu_cubic(((float)(base.x+xx)-coord.x)/FX_FILTER_X);
        value+=read_imagef(effect,GPU_NEAREST,base+(int2)(xx,yy))*weight;
        total+=weight;
    }
        }
        value/=max(total,0.00001f);
        value.w=clamp(value.w,0.0f,1.0f);
        value.xyz=clamp(value.xyz,0.0f,value.w);
        return value*FX_OPACITY;
    }
    '''
    if suffix:
        # Each effect has its own key, geometry and opacity constants.
        source = re.sub(r'\b(FX_[A-Z0-9_]+|KEY_[A-Z0-9_]+|NO_SCREEN|REMOVE_SPILL|gpu_key|gpu_sample_effect)\b',
                        lambda match: match.group(0) + suffix, source)
    return source


def gpu_opencl_graph(p, W, H, fps, dims, shader_dir, has_fx=True):
    """Generate geometry, separable Gaussian blur, custom key and GPU composition.

    Native FX is keyed before scaling, with premultiplied 16-bit RGBA storage.
    Background, source and final output use RGBA8, matching the 8-bit output
    codec while avoiding unnecessary 16-bit CPU conversion/transfers.
    Source alpha is preserved. Choke/feather are deliberately unsupported;
    the caller should choose the existing CPU path when either is nonzero.
    """
    if int(p.get('choke', 0)) or float(p.get('feather', 0)):
        raise ValueError('GPU path currently requires choke=feather=0')
    bw, bh = _gpu_dimension(dims['bg'])
    sw, sh = _gpu_dimension(dims['src'])
    if min(bw,bh,sw,sh,W,H) <= 0:
        raise ValueError('Unknown input dimensions')
    bk = max(1, p['bg_scale']/100)
    bg_scaled = _gpu_fit((bw,bh), (_gpu_even(W*bk),_gpu_even(H*bk)), True)
    crop_x = int((bg_scaled[0]-W)*p['bg_ox']/100)//2*2
    crop_y = int((bg_scaled[1]-H)*p['bg_oy']/100)//2*2
    canvas_match = re.search(r'(\d+)\s*[xX×]\s*(\d+)',p.get('canvas',''))
    full_width = int(canvas_match.group(1)) if canvas_match else W
    sigma = min(60,max(0,float(p.get('bg_blur',0))))*W/full_width
    reduction = min(4,max(1,int(sigma/3))) if p.get('speed')=='Nhanh nhất' else 1
    low_w, low_h = _gpu_even(W/reduction), _gpu_even(H/reduction)
    wx, wy = _gpu_weights(sigma*low_w/W), _gpu_weights(sigma*low_h/H)
    src_scale = max(.05,p['src_scale']/100)
    src_scaled = _gpu_fit((sw,sh),(_gpu_even(W*src_scale),_gpu_even(H*src_scale)),
                          p['src_mode'].startswith('Phủ'))
    src_x = int(W*p['src_cx']/100-src_scaled[0]/2)//2*2
    src_y = int(H*p['src_cy']/100-src_scaled[1]/2)//2*2
    constants = {
        'OUT_W': W, 'OUT_H': H, 'LOW_W': low_w, 'LOW_H': low_h,
        'BG_SCALE_X': bw/bg_scaled[0], 'BG_SCALE_Y': bh/bg_scaled[1],
        'BG_CROP_X':crop_x,'BG_CROP_Y':crop_y,'BG_OPACITY':p['bg_opacity']/100,
        'SRC_W':src_scaled[0],'SRC_H':src_scaled[1],'SRC_X':src_x,'SRC_Y':src_y,
        'SRC_OPACITY':p['src_opacity']/100,
    }
    source = '\n'.join(f'#define {k} {_gpu_float(v)}' for k,v in constants.items())+'\n'
    source += f'#define RX {(len(wx)-1)//2}\n#define RY {(len(wy)-1)//2}\n'
    source += '__constant float WX[] = {'+','.join(_gpu_float(w) for w in wx)+'};\n'
    source += '__constant float WY[] = {'+','.join(_gpu_float(w) for w in wy)+'};\n'
    source += r'''
const sampler_t GPU_LINEAR = CLK_NORMALIZED_COORDS_FALSE | CLK_ADDRESS_CLAMP_TO_EDGE | CLK_FILTER_LINEAR;
const sampler_t GPU_NEAREST = CLK_NORMALIZED_COORDS_FALSE | CLK_ADDRESS_CLAMP_TO_EDGE | CLK_FILTER_NEAREST;

__kernel void gpu_bg_horizontal(__write_only image2d_t dst, uint index, __read_only image2d_t bg) {
    int2 xy=(int2)(get_global_id(0),get_global_id(1));
    float4 value=0.0f;
    for(int offset=-RX;offset<=RX;offset++) {
        float2 low=(float2)(clamp((float)xy.x+0.5f+offset,0.5f,LOW_W-0.5f),
                            clamp((float)xy.y+0.5f,0.5f,LOW_H-0.5f));
        float2 output=low*(float2)(OUT_W/LOW_W,OUT_H/LOW_H);
        float2 input=(output+(float2)(BG_CROP_X,BG_CROP_Y))*(float2)(BG_SCALE_X,BG_SCALE_Y);
        value+=read_imagef(bg,GPU_LINEAR,input)*WX[offset+RX];
    }
    value.w=1.0f;
    write_imagef(dst,xy,value);
}

__kernel void gpu_bg_vertical(__write_only image2d_t dst, uint index, __read_only image2d_t horizontal) {
    int2 xy=(int2)(get_global_id(0),get_global_id(1));
    float4 value=0.0f;
    for(int offset=-RY;offset<=RY;offset++)
        value+=read_imagef(horizontal,GPU_NEAREST,xy+(int2)(0,offset))*WY[offset+RY];
    value.w=1.0f;
    write_imagef(dst,xy,value);
}

float gpu_cubic(float x) {
    x=fabs(x);
    if(x<=1.0f)return (1.4f*x-2.4f)*x*x+1.0f;
    if(x<2.0f)return ((-0.6f*x+3.0f)*x-4.8f)*x+2.4f;
    return 0.0f;
}
'''
    effects = []
    if has_fx:
        effects.append(('fx', p, ''))
    if second_effect(p):
        q = effect_params(second_params(p), second_effect(p))
        if q['choke'] or q['feather']:
            raise ValueError('GPU path requires effect 2 choke=feather=0')
        effects.append(('fx2', q, '2'))
    fx_arg = ''
    fx_compose = ''
    fx_label = ''
    for layer, params, suffix in effects:
        source += gpu_effect_shader(params, W, H, dims[layer], suffix)
        fx_arg += f', __read_only image2d_t effect{suffix}'
        fx_compose += (f'float4 foreground{suffix}=gpu_sample_effect{suffix}(effect{suffix},output); '
                       f'value=value*(1.0f-foreground{suffix}.w)+foreground{suffix}.xyz;\n')
        fx_label += f'[gp_key{suffix}]'
    source+='''
__kernel void gpu_compose(__write_only image2d_t dst, uint index,
                         __read_only image2d_t background, __read_only image2d_t original'''+fx_arg+''') {
    int2 xy=(int2)(get_global_id(0),get_global_id(1));
    float2 output=convert_float2(xy)+0.5f;
    float2 low=output*(float2)(LOW_W/OUT_W,LOW_H/OUT_H);
    float3 value=read_imagef(background,GPU_LINEAR,low).xyz;
    value=clamp(value*BG_OPACITY-(16.0f/219.0f)*(1.0f-BG_OPACITY),0.0f,1.0f);
    float2 src_position=output-(float2)(SRC_X,SRC_Y);
    if(src_position.x>=0.0f && src_position.y>=0.0f && src_position.x<SRC_W && src_position.y<SRC_H) {
        float2 src_coord=src_position*(float2)(get_image_width(original)/SRC_W,get_image_height(original)/SRC_H);
        float4 src=read_imagef(original,GPU_LINEAR,src_coord);
        float alpha=src.w*SRC_OPACITY;
        value=value*(1.0f-alpha)+src.xyz*alpha;
    }
    '''+fx_compose+'''
    write_imagef(dst,xy,(float4)(clamp(value,0.0f,1.0f),1.0f));
}
'''
    shader_dir = Path(shader_dir)
    shader_dir.mkdir(parents=True,exist_ok=True)
    shader_path = shader_dir/('overlay_'+hashlib.sha256(source.encode()).hexdigest()[:24]+'.cl')
    if not shader_path.exists():
        temporary = None
        try:
            with tempfile.NamedTemporaryFile('w',encoding='ascii',dir=shader_dir,suffix='.tmp',delete=False) as f:
                temporary=f.name;f.write(source)
            os.replace(temporary,shader_path)
        finally:
            if temporary and os.path.exists(temporary):os.remove(temporary)
    quoted=_gpu_filter_path(shader_path)
    rate='setpts=PTS-STARTPTS,' + (f'fps={fps},' if fps else '')
    graph=(f'[0:v]{rate}format=gbrp,format=rgba,hwupload[gp_bg];'
           f'[gp_bg]program_opencl=source={quoted}:kernel=gpu_bg_horizontal:inputs=1:size={low_w}x{low_h}')
    if len(wy)>1:
        graph+=(f'[gp_blur_h];[gp_blur_h]program_opencl=source={quoted}:kernel=gpu_bg_vertical:'
                f'inputs=1:size={low_w}x{low_h}')
    graph+=(f'[gp_blur];[1:v]{rate}format=gbrap,format=rgba,hwupload[gp_src];')
    for index, (layer, params, suffix) in enumerate(effects, 2):
        fx_format = 'rgba' if p.get('speed') == 'Nhanh nhất' else 'rgba64le'
        graph += (f'[{index}:v]{rate}format=gbrap,format={fx_format},hwupload[gp_fx{suffix}];'
                  f'[gp_fx{suffix}]program_opencl=source={quoted}:kernel=gpu_key{suffix}:inputs=1[gp_key{suffix}];')
    graph+=(f'[gp_blur][gp_src]{fx_label}program_opencl=source={quoted}:kernel=gpu_compose:'
            f'inputs={2 + len(effects)}:size={W}x{H},hwdownload,format=rgba,format=yuv420p,setsar=1[v]')
    return graph,str(shader_path)


GPU_SHADER_DIR = os.path.join(tempfile.gettempdir(), 'batch_overlay_tool', 'opencl_v1')


def gpu_ffmpeg_candidates():
    candidates = [os.path.join(APP_DIR, 'ffmpeg', 'bin', 'ffmpeg-gpu.exe'),
                  os.path.join(APP_DIR, 'ffmpeg-gpu.exe'), shutil.which('ffmpeg'), FFMPEG]
    result = []
    for path in candidates:
        if path and os.path.isfile(path) and os.path.normcase(path) not in [os.path.normcase(p) for p in result]:
            result.append(path)
    return result


def encoder_works(binary, encoder):
    cmd = [binary, '-hide_banner', '-loglevel', 'error', '-nostdin',
           '-f', 'lavfi', '-i', 'color=s=1280x720:r=25:d=0.08',
           '-frames:v', '2', '-c:v', encoder, '-f', 'null', '-']
    result = subprocess.run(cmd, capture_output=True, creationflags=NOWIN, timeout=15)
    return result.returncode == 0, result.stderr.decode('utf-8', 'replace')[-1500:]


def detect_gpu_processing(preferred='nvenc'):
    errors = []
    for binary in gpu_ffmpeg_candidates():
        try:
            listing = subprocess.run([binary, '-hide_banner', '-filters'], capture_output=True,
                                     creationflags=NOWIN, timeout=10).stdout.decode('utf-8', 'replace')
            if 'program_opencl' not in listing:
                continue
            scan = subprocess.run([binary, '-hide_banner', '-loglevel', 'verbose',
                                   '-init_hw_device', 'opencl=scan:,device_type=gpu',
                                   '-f', 'lavfi', '-i', 'color=s=16x16:d=0.04',
                                   '-frames:v', '1', '-f', 'null', '-'], capture_output=True,
                                  creationflags=NOWIN, timeout=10)
            devices = re.findall(r'\]\s+(\d+\.\d+):\s+([^\r\n]+)', scan.stderr.decode('utf-8', 'replace'))
            vendor = {'nvenc':'nvidia', 'qsv':'intel', 'amf':'amd'}.get(preferred, 'nvidia')
            def rank(item):
                name = item[1].lower()
                matches = vendor in name or vendor == 'amd' and ('radeon' in name or 'advanced micro devices' in name)
                return (not matches, 'nvidia' not in name, item[0])
            selectors = [('opencl=ocl:'+index+',device_type=gpu', name) for index,name in sorted(devices,key=rank)[:2]]
            if not selectors:
                selectors = [('opencl=ocl:,device_type=gpu', 'GPU OpenCL')]
            p = dict(DEFAULTS, canvas='1280x720 (ngang)')
            graph, _ = gpu_opencl_graph(p, 32, 18, '25',
                                       dict(bg=(32,18), src=(32,18), fx=(32,18)), GPU_SHADER_DIR, True)
            for selector, device_name in selectors:
                cmd = [binary, '-hide_banner', '-loglevel', 'error', '-nostdin',
                       '-init_hw_device', selector, '-filter_hw_device', 'ocl']
                for color in ('black', 'red', 'green'):
                    cmd += ['-f', 'lavfi', '-i', f'color={color}:s=32x18:r=25:d=0.04']
                cmd += ['-filter_complex_threads', '1', '-filter_complex', graph,
                        '-map', '[v]', '-frames:v', '1', '-f', 'null', '-']
                r = subprocess.run(cmd, capture_output=True, creationflags=NOWIN, timeout=25)
                if r.returncode == 0:
                    encode_binary = binary
                    if preferred == 'nvenc':
                        works, reason = encoder_works(binary, 'h264_nvenc')
                        if not works:
                            compatible, _ = encoder_works(FFMPEG, 'h264_nvenc')
                            if not compatible:
                                errors.append(reason)
                                continue
                            encode_binary = FFMPEG
                    return dict(available=True, binary=binary, encode_binary=encode_binary,
                                device=selector, name=device_name, error='')
                errors.append(r.stderr.decode('utf-8', 'replace')[-2000:])
        except Exception as exc:
            errors.append(str(exc))
    return dict(available=False, binary=None, error='\n'.join(errors) or 'Không có FFmpeg hỗ trợ OpenCL')


def gpu_processing_reason(p, available, paths=()):
    if not p.get('gpu_processing', True):
        return 'Đã tắt xử lý layer bằng GPU'
    if not available:
        return 'Bộ lọc GPU không khả dụng trên máy này'
    if p.get('speed') == 'Chính xác (chậm)' or p.get('_key_exact'):
        return 'Chế độ chính xác dùng bộ lọc CPU'
    if p['choke'] or p['feather'] or (second_effect(p) and (p.get('fx2_choke') or p.get('fx2_feather'))):
        return 'Co viền / Feather đang dùng bộ lọc CPU để giữ đúng thiết lập'
    if p.get('auto_resources', True) and p.get('speed') == 'Cân bằng' and p.get('bg_blur', 0) > 20:
        return 'Blur lớn ở chế độ Cân bằng dùng bộ lọc CPU có chi phí thấp hơn'
    for path in tuple(paths) + ((second_effect(p),) if second_effect(p) else ()):
        if path:
            info = probe(path)
            if info.get('rotation', 0) % 360 or info.get('sar', '1:1') not in ('1:1', '0:1', 'N/A'):
                return 'Video có thông số xoay / tỉ lệ điểm ảnh đặc biệt; dùng CPU để giữ đúng hình'
    return ''


def gpu_input_preparation(p, paths, dims, W, H, enc):
    """Resize opaque background/source before RGB transfer; keep effects native for keying.

    H.264 NVDEC is limited to 4096 on the target GPU. Large H.264 inputs
    deliberately use threaded software decode, then YUV downscaling.
    """
    prepared = {}
    if p.get('_gpu_io_legacy') or p.get('speed') != 'Nhanh nhất':
        return prepared
    for layer in ('bg', 'src'):
        path = paths.get(layer)
        if not path:
            continue
        meta = probe(path)
        native = dims[layer]
        factor = max(1 if layer == 'bg' else .05, p[layer+'_scale']/100)
        box = (_gpu_even(W*factor), _gpu_even(H*factor))
        target = _gpu_fit(native, box, layer == 'bg' or p['src_mode'].startswith('Phủ'))
        # No upscaling before composition; no resampling of alpha/key effects.
        resized = target if target[0] < native[0] and target[1] < native[1] else native
        if layer == 'bg' and p.get('bg_proxy', True):
            resized = background_proxy_dimensions(p, path) or resized
        codec = meta.get('codec')
        limit = 4096 if codec == 'h264' else 8192
        cuda = (layer == 'src' and enc == 'nvenc' and p.get('hwdec', True) and not p.get('_disable_cuda')
                and codec in ('h264', 'hevc') and meta.get('pix_fmt') == 'yuv420p'
                and max(native) <= limit and min(native) >= 128
                and native[0]*native[1] >= 1280*720)
        if cuda:
            pre = (f'scale_cuda={resized[0]}:{resized[1]}:format=yuv420p:'
                   'interp_algo=bilinear:passthrough=0,hwdownload,format=yuv420p,')
        elif resized != native:
            pre = f'scale={resized[0]}:{resized[1]}:flags=bilinear,'
        else:
            pre = ''
        if pre:
            dims[layer] = resized
            prepared[layer] = dict(cuda=cuda, filter=pre, original=native, resized=resized)
    return prepared


class RenderPipeline:
    def __init__(self, producer, consumer):
        self.producer, self.consumer = producer, consumer

    def __contains__(self, value):
        return value in self.producer


def build_gpu_cmd(p, bg, src, fx, out, enc, speed, info, binary, device='opencl=ocl:,device_type=gpu', encode_binary=None):
    start, duration = clip_range(p, info)
    with_fx = bool(fx and p['fx_opacity'] > 0)
    p = effect_params(p, fx if with_fx else None)
    W, H = parse_canvas(p['canvas'])
    paths = dict(bg=bg, src=src, fx=fx if with_fx else None, fx2=second_effect(p))
    dims = {}
    for layer, path in paths.items():
        if path:
            data = probe(path)
            dims[layer] = (data['w'], data['h'])
    preparation = gpu_input_preparation(p, paths, dims, W, H, enc)
    graph, _ = gpu_opencl_graph(p, W, H, info['fps_str'], dims, GPU_SHADER_DIR, with_fx)
    for index, layer in enumerate(('bg', 'src')):
        if layer in preparation:
            marker = f'[{index}:v]'
            graph = graph.replace(marker, marker + preparation[layer]['filter'], 1)
    plan = p.get('_render_plan') or render_plan(p, enc)
    cmd = [binary, '-y', '-hide_banner', '-loglevel', 'error', '-nostats', '-nostdin',
           '-progress', 'pipe:1', '-init_hw_device', device,
           '-filter_hw_device', 'ocl', '-filter_complex_threads', str(plan['filter_threads'])]
    decode = ['-threads', str(plan['decoder_threads'])]
    for layer in ('bg', 'src', 'fx', 'fx2'):
        path = paths.get(layer)
        if not path:
            continue
        if preparation.get(layer, {}).get('cuda'):
            cmd += ['-hwaccel', 'cuda', '-hwaccel_output_format', 'cuda', '-extra_hw_frames', '4']
        cmd += decode
        if layer == 'src':
            cmd += source_input(path, start)
        else:
            cmd += ['-stream_loop', '-1', '-i', path]
    cmd += ['-filter_complex', graph, '-map', '[v]', '-map', '1:a?']
    if encode_binary and os.path.normcase(encode_binary) != os.path.normcase(binary):
        # NUT transports raw frames + PCM with timestamps; no intermediate video
        # file or extra lossy encode. Progress belongs to the final encoder only.
        index = cmd.index('-progress')
        del cmd[index:index+2]
        cmd += ['-c:v', 'rawvideo', '-pix_fmt', 'yuv420p', '-threads', '2',
                '-c:a', 'pcm_s16le', '-t', f'{duration:.6f}', '-f', 'nut', 'pipe:1']
        consumer = [encode_binary, '-y', '-hide_banner', '-loglevel', 'error',
                    '-nostats', '-nostdin', '-progress', 'pipe:1', '-i', 'pipe:0',
                    '-map', '0:v:0', '-map', '0:a?'] + encoder_args(enc, speed)
        consumer += ['-threads', str(plan['encoder_threads']), '-c:a', 'aac', '-b:a', '192k',
                     '-movflags', '+faststart', '-f', 'mp4', out]
        return RenderPipeline(cmd, consumer)
    cmd += encoder_args(enc, speed)
    cmd += ['-threads', str(plan['encoder_threads']), '-c:a', 'aac', '-b:a', '192k',
            '-t', f'{duration:.6f}', '-movflags', '+faststart', '-f', 'mp4', out]
    return cmd


def grab_gpu_full(p, bg, src, fx, t, W, H, gpu_info):
    with_fx = bool(fx and p['fx_opacity'] > 0)
    p = effect_params(p, fx if with_fx else None)
    dims = {}
    for layer, path in (('bg',bg),('src',src),('fx',fx if with_fx else None),('fx2',second_effect(p))):
        if path:
            data = probe(path)
            dims[layer] = (data['w'], data['h'])
        elif layer in ('bg', 'src'):
            dims[layer] = (640,360)
    graph, _ = gpu_opencl_graph(p,W,H,None,dims,GPU_SHADER_DIR,with_fx)
    cmd = [gpu_info['binary'], '-hide_banner', '-loglevel', 'error', '-nostdin',
           '-init_hw_device', gpu_info.get('device','opencl=ocl:,device_type=gpu'), '-filter_hw_device','ocl']
    cmd += _seek_in(bg,t) + _seek_source(p, src, t)
    if with_fx:
        cmd += _seek_in(fx,t)
    if second_effect(p):
        cmd += _seek_in(second_effect(p),t)
    return _run_png(cmd+['-filter_complex',graph,'-map','[v]']+PNG_OUT)


ENCODER_ERRORS = {}

BACKGROUND_CACHE = os.path.join(os.environ.get('LOCALAPPDATA', tempfile.gettempdir()),
                                'BatchOverlayTool', 'cache', 'backgrounds_360p_v1')
_background_locks = {}
_background_guard = threading.Lock()


def background_proxy_dimensions(p, path):
    if not p.get('bg_proxy', True) or not path:
        return None
    meta = probe(path)
    w, h = meta['w'], meta['h']
    if min(w, h) <= 0:
        return None
    sar = meta.get('sar', '1:1')
    if sar not in ('1:1', '0:1', 'N/A'):
        try:
            numerator, denominator = map(float, sar.split(':'))
            if numerator > 0 and denominator > 0:
                w *= numerator/denominator
        except (ValueError, ZeroDivisionError):
            pass
    # FFmpeg autorotates during proxy creation; normalize to square display pixels.
    if round(meta.get('rotation', 0)) % 180 == 90:
        w, h = h, w
    limit = (640, 360) if w >= h else (360, 640)
    ratio = min(1, limit[0]/w, limit[1]/h)
    size = (_even(w*ratio), _even(h*ratio))
    return size if ratio < 1 or size != (meta['w'], meta['h']) or sar not in ('1:1', '0:1', 'N/A') else None


def background_proxy_target(p, path):
    size = background_proxy_dimensions(p, path)
    if not size:
        return None, None
    stat = os.stat(path)
    signature = json.dumps([1, os.path.normcase(os.path.abspath(path)), stat.st_size, stat.st_mtime_ns, size])
    key = hashlib.sha256(signature.encode()).hexdigest()
    return os.path.join(BACKGROUND_CACHE, key + '.mp4'), size


def detect_encoders():
    res = {}
    ENCODER_ERRORS.clear()
    if not FFMPEG:
        ENCODER_ERRORS['ffmpeg'] = 'Không tìm thấy FFmpeg'
        return res
    try:
        listing = subprocess.run([FFMPEG, '-hide_banner', '-encoders'], capture_output=True,
                                 text=True, encoding='utf-8', errors='replace',
                                 creationflags=NOWIN, timeout=10).stdout
    except Exception as exc:
        ENCODER_ERRORS['ffmpeg'] = str(exc)
        return res
    for key, name in (('nvenc', 'h264_nvenc'), ('qsv', 'h264_qsv'), ('amf', 'h264_amf')):
        if name not in listing:
            ENCODER_ERRORS[key] = 'Bản FFmpeg này không có ' + name
            res[key] = False
            continue
        cmd = [FFMPEG, '-hide_banner', '-loglevel', 'error', '-nostdin', '-f', 'lavfi', '-i',
               'color=c=black:s=320x240:r=25:d=0.5'] + encoder_args(key, 'fast') + \
              ['-frames:v', '5', '-f', 'null', '-']
        try:
            r = subprocess.run(cmd, capture_output=True, creationflags=NOWIN, timeout=20)
            res[key] = (r.returncode == 0)
            if r.returncode:
                ENCODER_ERRORS[key] = r.stderr.decode('utf-8', 'replace')[:2400]
        except Exception as exc:
            res[key] = False
            ENCODER_ERRORS[key] = str(exc)
    return res


def unique_out(folder, stem):
    path = os.path.join(folder, stem + '.mp4')
    n = 2
    while os.path.exists(path):
        path = os.path.join(folder, f"{stem}_{n}.mp4")
        n += 1
    return path


# ----------------------------------------------------------------------------
# Lấy khung hình xem trước (PNG) bằng ffmpeg
# ----------------------------------------------------------------------------
PNG_OUT = ['-frames:v', '1', '-f', 'image2pipe', '-vcodec', 'png', '-']


def _pv_base():
    return [FFMPEG, '-hide_banner', '-loglevel', 'error', '-nostdin']


def _seek_in(path, t):
    if not path:
        return ['-f', 'lavfi', '-i', 'color=c=0x202020:s=640x360:r=25:d=1']
    d = probe(path)['dur']
    if d > 0.2:
        t = t % (d - 0.1)
    return ['-ss', f"{t:.3f}", '-i', path]


def _seek_source(p, path, t):
    if not path or p['trim_mode'] == TRIM_OFF:
        return _seek_in(path, t)
    info = probe(path)
    start, duration = clip_range(p, info)
    # The last slider position must stay inside the selected clip, never wrap to zero.
    num, _, den = info['fps_str'].partition('/')
    frame = float(den or 1) / float(num)
    return source_input(path, start + min(t, max(0., duration - frame)))


def _run_png(cmd):
    try:
        r = subprocess.run(cmd, capture_output=True, creationflags=NOWIN, timeout=60)
    except Exception as e:
        return None, str(e)
    if r.returncode == 0 and r.stdout[:4] == b'\x89PNG':
        return r.stdout, ''
    return None, r.stderr.decode('utf-8', 'replace')[-600:]


def grab_base(p, bg, src, t, PW, PH):
    cmd = _pv_base() + _seek_in(bg, t) + _seek_source(p, src, t) + \
        ['-filter_complex', build_filter(dict(p, fx2_enabled=False), PW, PH, None, False), '-map', '[v]'] + PNG_OUT
    return _run_png(cmd)


def grab_fx(p, fx, t, PW, raw=False):
    if not fx:
        return None, 'Chưa có hiệu ứng'
    p = effect_params(p, fx) if not raw else p
    ew = fx_width(p, PW)
    if raw:
        cmd = _pv_base() + _seek_in(fx, t) + \
            ['-vf', f"format=gbrap,scale={ew}:-2:flags=bicubic"] + PNG_OUT
    else:
        cmd = _pv_base() + _seek_in(fx, t) + \
            ['-filter_complex', fx_fragment(p, PW, '0:v', 'fx', rgba_out=True),
             '-map', '[fx]'] + PNG_OUT
    return _run_png(cmd)


def grab_full(p, bg, src, fx, t, PW, PH):
    p = effect_params(p, fx)
    ins = _seek_in(bg, t) + _seek_source(p, src, t)
    if fx:
        ins += _seek_in(fx, t)
    if second_effect(p):
        ins += _seek_in(second_effect(p), t)
    cmd = _pv_base() + ins + \
        ['-filter_complex', build_filter(p, PW, PH, None, bool(fx)), '-map', '[v]'] + PNG_OUT
    return _run_png(cmd)


# ----------------------------------------------------------------------------
# Giao diện
# ----------------------------------------------------------------------------
if tk is not None:

    class SecondsVar(tk.StringVar):
        """Keep editable decimal text in Tk and expose seconds to config and render code."""
        def set(self, value):
            super().set(seconds_text(value) if isinstance(value, (int, float)) else value)

        def get(self):
            value = super().get().replace(',', '.')
            return float(value) if value not in ('', '.') else 0.

    class App(tk.Tk):
        PW_MAX, PH_MAX = 760, 430

        def __init__(self):
            super().__init__()
            configure_fonts(self)
            self.title(f"Batch Overlay Tool v{updater.CURRENT_VERSION} - Làm oppa video và Làm ảnh")
            self.story = None
            self.story_mode = False
            self.update_busy = False
            self.geometry("1420x900")
            self.minsize(1300, 800)
            self.style = ttk.Style(self)
            try:
                self.style.theme_use('clam')
            except Exception:
                pass

            self.cfg = load_config()
            self.preset_error = None
            try:
                self.presets = load_presets()
            except Exception as exc:
                self.presets = {}
                self.preset_error = str(exc)
            self._applying_preset = False
            self._loading_folder_settings = True
            self.folder_save_timer = None
            self.trim_editor = None
            self.group_editing = False
            self.group_trim_vars = {key: SecondsVar(value='0') for key in TRIM_FIELDS}
            self.folder_settings = migrate_folder_profiles(self.cfg)
            self.vars = {}
            self.scales = []
            self.ui_q = queue.Queue()
            self.gen = {'base': 0, 'fx': 0}
            self.timers = {}
            self.pick_mode = False
            self.pick_ready = False
            self.playing = False
            self.preview_position = None
            self.play_id = 0
            self.play_proc = None
            self.play_frames = queue.Queue(maxsize=3)
            self.drag = None
            self.layer_cache = None
            self.layer_cache_key = None
            self.preview_busy = False
            self.preview_pending = False
            self.queue = [d for d in self.cfg.get('queue', []) if os.path.isdir(d)]
            for folder in self.queue:
                self.folder_settings.setdefault(folder_identity(folder), visual_settings(self.cfg))
            self.qstatus = {}
            self.bg_files, self.src_files, self.fx_files = [], [], []
            self.pv_folder = None
            self.pv_bg = None
            self.dims = {'bg': None, 'src': None}
            self.img_base = None
            self.img_fx = None
            self.procs = set()
            self.proc_lock = threading.Lock()
            self.stop_ev = threading.Event()
            self.enc_ok = {}
            self.enc_detecting = True
            self.gpu_processing_info = dict(available=False, binary=None, error='Chưa kiểm tra')
            self.gpu_processing_failed = False
            self.rendering = False
            self.active_jobs = 0
            self.render_timing = None
            self.render_time_after = None
            self.theme = self.cfg.get('theme', 'dark')

            self.build_ui()
            self.apply_theme(self.theme)
            self.protocol("WM_DELETE_WINDOW", self.on_close)
            self._closing = False
            self._poll_timer = self.after(60, self.poll)
            self._loading_folder_settings = False
            self.refresh_queue()
            self.reload_dirs()
            threading.Thread(target=self.detect_thread, daemon=True).start()
            update_ui.scan_shortcuts(self)
            update_ui.schedule_startup_check(self)

        def commit_presets(self, presets, selected):
            if self.preset_error:
                messagebox.showerror('Không thể lưu bộ thông số',
                                     'File bộ thông số đang bị lỗi: ' + self.preset_error +
                                     '\nFile cũ được giữ nguyên.', parent=self)
                return False
            try:
                write_presets(presets)
            except Exception as exc:
                messagebox.showerror('Không lưu được', str(exc), parent=self)
                return False
            self.presets = presets
            self.cb_preset['values'] = sorted(presets)
            self.preset_name.set(selected)
            return True

        def save_new_preset(self):
            name = simpledialog.askstring('Lưu bộ thông số', 'Đặt tên cho bộ thông số:', parent=self)
            if name is None:
                return
            name = name.strip()
            if not name or len(name) > 80:
                messagebox.showwarning('Tên không hợp lệ', 'Nhập tên từ 1 đến 80 ký tự.', parent=self)
                return
            if name in self.presets and not messagebox.askyesno('Tên đã tồn tại',
                    f'Ghi đè bộ thông số “{name}”?', parent=self):
                return
            presets = dict(self.presets)
            presets[name] = self.get_params()
            if self.commit_presets(presets, name):
                self.lbl_status.config(text='Đã lưu: ' + name)
                self.log('Đã lưu bộ thông số: ' + name)

        def update_preset(self):
            name = self.preset_name.get()
            if name not in self.presets:
                return self.save_new_preset()
            if not messagebox.askyesno('Cập nhật bộ thông số', f'Lưu thông số hiện tại đè lên “{name}”?', parent=self):
                return
            presets = dict(self.presets)
            presets[name] = self.get_params()
            if self.commit_presets(presets, name):
                self.lbl_status.config(text='Đã cập nhật: ' + name)

        def delete_preset(self):
            name = self.preset_name.get()
            if name in self.presets and messagebox.askyesno('Xóa bộ thông số', f'Xóa bộ “{name}”?', parent=self):
                presets = dict(self.presets)
                del presets[name]
                if self.commit_presets(presets, ''):
                    self.lbl_status.config(text='Đã xóa: ' + name)

        def apply_preset(self, event=None):
            if not self.finish_trim_edit():
                return
            name = self.preset_name.get()
            if name not in self.presets:
                return
            if self.rendering:
                messagebox.showinfo('Đang xuất video', 'Dừng xuất video trước khi đổi bộ thông số.', parent=self)
                return
            try:
                params = validate_preset(self.presets[name])
            except ValueError as exc:
                messagebox.showerror('Không áp dụng được', str(exc), parent=self)
                return
            params['out_dir'] = self.vars['out_dir'].get()  # A visual preset must not redirect this source's output.
            self.pause_preview()
            for timer in self.timers.values():
                self.after_cancel(timer)
            self.timers.clear()
            self.gen['fx'] += 1
            self.layer_cache = self.layer_cache_key = None
            self.pick_mode = self.pick_ready = False
            self.cv.config(cursor='')
            self.btn_pick.config(text='🎯 Hút màu (click vào hiệu ứng)')
            self._applying_preset = True
            try:
                for key, value in params.items():
                    if key in self.vars:
                        self.vars[key].set(value)
                self.update_idletasks()
            finally:
                self._applying_preset = False
            self.cfg.update(params)
            self.PW, self.PH = self.calc_preview_size()
            self.cv.config(width=self.PW, height=self.PH)
            self.cb_fx.set('')  # reload_dirs selects the effect stored in this preset.
            self.update_swatch()
            self.reload_dirs()
            self.lbl_status.config(text='Đã áp dụng: ' + name)
            self.log('Đã áp dụng bộ thông số: ' + name)
            self.capture_folder_settings(persist=True)

        # ---------------- helpers -----------------
        def v(self, key, kind):
            cls = {'s': tk.StringVar, 'i': tk.IntVar, 'b': tk.BooleanVar, 'seconds': SecondsVar}[kind]
            if key.startswith(('bg_', 'src_', 'fx_', 'fx2_')) and key.rsplit('_', 1)[-1] in ('scale', 'ox', 'oy', 'cx', 'cy', 'opacity', 'blur'):
                cls = tk.DoubleVar
            value = self.cfg.get(key, DEFAULTS[key])
            var = cls(value=seconds_text(value) if kind == 'seconds' else value)
            self.vars[key] = var
            if key in FOLDER_VISUAL_KEYS:
                var.trace_add('write', self.folder_setting_changed)
            return var

        def folder_setting_changed(self, *_):
            if self._loading_folder_settings or self._applying_preset or not self.pv_folder:
                return
            self.capture_folder_settings()
            if self.folder_save_timer:
                self.after_cancel(self.folder_save_timer)
            self.folder_save_timer = self.after(700, self.persist_folder_settings)

        def capture_folder_settings(self, persist=False):
            if self.pv_folder and not self._loading_folder_settings:
                try:
                    values = {key: self.vars[key].get() for key in FOLDER_VISUAL_KEYS if key in self.vars}
                    key = folder_identity(self.pv_folder)
                    previous = self.folder_settings.get(key, {})
                    self.folder_settings[key] = visual_settings(values)
                    if not self.rendering and queue_trim_values(previous) != queue_trim_values(values):
                        self.refresh_queue_trim(key)
                except tk.TclError:
                    return
            if persist:
                self.persist_folder_settings()

        def persist_folder_settings(self, *, profiles=None):
            if profiles is None:
                profiles = self.folder_settings
            candidate = dict(self.cfg, queue=list(self.queue),
                             folder_settings={key: dict(value) for key, value in profiles.items()})
            # Commit a bulk change only after the atomic file replacement succeeds.
            if not save_config(candidate):
                self.log('Không lưu được thông số thư mục vào file cấu hình')
                return False
            if self.folder_save_timer:
                self.after_cancel(self.folder_save_timer)
                self.folder_save_timer = None
            self.cfg = candidate
            self.folder_settings = profiles
            return True

        def get_params(self):
            return {k: var.get() for k, var in self.vars.items()}

        def post(self, fn):
            self.ui_q.put(fn)

        def poll(self):
            self._poll_timer = None
            try:
                while not self._closing:
                    self.ui_q.get_nowait()()
            except queue.Empty:
                pass
            # A completed update may have closed this window from a queued callback.
            if not self._closing:
                self._poll_timer = self.after(60, self.poll)

        def log(self, msg):
            def f():
                self.txt.config(state='normal')
                self.txt.insert('end', msg + '\n')
                self.txt.see('end')
                self.txt.config(state='disabled')
            self.post(f)

        def debounce(self, name, fn, ms=220):
            if name in self.timers:
                self.after_cancel(self.timers[name])
            def run():
                self.timers.pop(name, None)
                fn()
            self.timers[name] = self.after(ms, run)

        def throttle(self, name, fn, ms=140):
            if name in self.timers:
                return

            def run():
                self.timers.pop(name, None)
                fn()
            self.timers[name] = self.after(ms, run)

        def switch_mode(self, story):
            if story == self.story_mode or self.rendering or self.update_busy or not self.finish_trim_edit():
                return
            original = (self.batch_presets, self.batch_main, self.batch_bottom)
            if story:
                if self.story is None:
                    from story_ui import StoryEditor
                    self.story = StoryEditor(self, APP_DIR, FFMPEG, FFPROBE, encoder_args)
                self.pause_preview()
                self.capture_folder_settings(persist=True)
                for widget in original:
                    widget.grid_remove()
                self.story.grid(row=1, column=0, rowspan=2, sticky='nsew', padx=10, pady=(4, 10))
                self.story.show(THEMES[self.theme])
            else:
                self.story.hide()
                self.story.grid_remove()
                for widget in original:
                    widget.grid()
            self.story_mode = story
            self.batch_mode_btn.configure(style='TButton' if story else 'Accent.TButton')
            self.story_mode_btn.configure(style='Accent.TButton' if story else 'TButton')

        # ---------------- dựng UI -----------------
        def build_ui(self):
            self.columnconfigure(0, weight=1)
            self.rowconfigure(1, weight=1)

            # --- thanh trên cùng
            bar = ttk.Frame(self)
            bar.grid(row=0, column=0, sticky='ew', padx=10, pady=(8, 2))
            bar.columnconfigure(1, weight=1)
            modes = ttk.Frame(bar)
            modes.grid(row=0, column=0, sticky='w')
            self.batch_mode_btn = ttk.Button(modes, text="1 · Làm oppa video", style='Accent.TButton',
                                             command=lambda: self.switch_mode(False))
            self.batch_mode_btn.pack(side='left')
            self.story_mode_btn = ttk.Button(modes, text="2 · Làm ảnh",
                                             command=lambda: self.switch_mode(True))
            self.story_mode_btn.pack(side='left', padx=6)
            ttk.Label(modes, text="Thoát sẽ đặt lại cả hai chế độ", style='Muted.TLabel').pack(
                side='left', padx=8)
            self.lbl_gpu = ttk.Label(bar, text="Đang dò GPU...", style='Muted.TLabel', width=35, anchor='e')
            self.lbl_gpu.grid(row=0, column=1, sticky='ew', padx=10)
            self.btn_theme = ttk.Button(bar, text="", width=9, command=self.toggle_theme)
            self.btn_theme.grid(row=0, column=2)
            self.btn_update = ttk.Button(bar, text='Cập nhật phần mềm',
                                         command=lambda: update_ui.open_updates(self))
            self.btn_update.grid(row=0, column=3, padx=(8, 0))
            saved = self.batch_presets = ttk.Frame(bar)
            saved.grid(row=1, column=0, columnspan=4, sticky='ew', pady=(8, 2))
            ttk.Label(saved, text="Bộ thông số đã lưu").pack(side='left', padx=(0, 8))
            self.preset_name = tk.StringVar()
            self.cb_preset = ttk.Combobox(saved, textvariable=self.preset_name,
                                         values=sorted(self.presets), state='readonly', width=30)
            self.cb_preset.pack(side='left', padx=4)
            self.cb_preset.bind('<<ComboboxSelected>>', self.apply_preset)
            ttk.Button(saved, text="Lưu bộ mới", command=self.save_new_preset).pack(side='left', padx=4)
            ttk.Button(saved, text="Cập nhật bộ này", command=self.update_preset).pack(side='left', padx=4)
            ttk.Button(saved, text="Áp dụng lại", command=self.apply_preset).pack(side='left', padx=4)
            ttk.Button(saved, text="Xóa bộ", command=self.delete_preset).pack(side='left', padx=4)


            top = self.batch_main = ttk.Frame(self)
            top.grid(row=1, column=0, sticky='nsew', padx=10, pady=4)
            top.columnconfigure(0, weight=1)
            top.columnconfigure(1, weight=1)
            top.rowconfigure(0, weight=1)

            # --- trái: xem trước
            left = ttk.LabelFrame(top, text=" Màn hình xem trước ")
            left.grid(row=0, column=0, sticky='n', padx=(0, 10))
            self.PW, self.PH = self.calc_preview_size()

            sel = ttk.Frame(left)
            sel.grid(row=0, column=0, sticky='w', padx=6, pady=(4, 0))
            ttk.Label(sel, text="Chuột đang điều khiển:").pack(side='left')
            self.active = tk.StringVar(value='fx')
            for key in ('bg', 'src', 'fx', 'fx2'):
                ttk.Radiobutton(sel, text=LAYER_NAMES[key], value=key, variable=self.active,
                                command=self.update_box).pack(side='left', padx=8)

            self.cv = tk.Canvas(left, width=self.PW, height=self.PH, highlightthickness=0)
            self.cv.grid(row=1, column=0, padx=6, pady=6)
            self.it_base = self.cv.create_image(0, 0, anchor='nw')
            self.it_fx = self.cv.create_image(0, 0, anchor='center')
            self.it_box = self.cv.create_rectangle(0, 0, 0, 0, outline='#00e5ff', width=2, dash=(5, 3))
            self.it_msg = self.cv.create_text(10, 10, anchor='nw', fill='#ffcc00',
                                              font=ui_font(10), text='')
            self.cv.bind('<ButtonPress-1>', self.on_press)
            self.cv.bind('<B1-Motion>', self.on_drag)
            self.cv.bind('<ButtonRelease-1>', self.on_release)
            self.cv.bind('<MouseWheel>', lambda e: self.wheel_step((0.2 if e.state & 1 else 2) * (1 if e.delta > 0 else -1)))
            self.cv.bind('<Button-4>', lambda e: self.wheel_step(+5))
            self.cv.bind('<Button-5>', lambda e: self.wheel_step(-5))

            ttk.Label(left, style='Muted.TLabel',
                      text="Chọn layer ở trên  •  kéo chuột = dời  •  lăn chuột = zoom  •  Shift + lăn = chỉnh nhỏ"
                      ).grid(row=2, column=0)

            tr = ttk.Frame(left)
            tr.grid(row=3, column=0, sticky='ew', padx=6, pady=(4, 0))
            tr.columnconfigure(1, weight=1)
            ttk.Label(tr, text="Thời điểm").grid(row=0, column=0, padx=(0, 6))
            self.t_var = tk.IntVar(value=100)
            sc = tk.Scale(tr, from_=0, to=1000, orient='horizontal', variable=self.t_var,
                          showvalue=False, width=12, sliderlength=16, bd=0, highlightthickness=0,
                          command=self.seek_preview)
            sc.grid(row=0, column=1, sticky='ew')
            self.scales.append(sc)
            self.btn_play = ttk.Button(tr, text="Phát", command=self.toggle_play)
            self.btn_play.grid(row=0, column=2, padx=6)
            self.lbl_time = ttk.Label(tr, text="00:00 / 00:00")
            self.lbl_time.grid(row=0, column=3)
            ttk.Label(left, text="Phát xem trước không có âm thanh", style='Muted.TLabel').grid(row=5, column=0)

            row = ttk.Frame(left)
            row.grid(row=4, column=0, sticky='ew', padx=6, pady=4)
            ttk.Label(row, text="Video nguồn").grid(row=0, column=0, sticky='w')
            self.cb_src = ttk.Combobox(row, state='readonly', width=16)
            self.cb_src.grid(row=0, column=1, padx=4)
            self.cb_src.bind('<<ComboboxSelected>>', self.restart_preview)
            ttk.Label(row, text="Hiệu ứng 1").grid(row=0, column=2, sticky='w', padx=(10, 0))
            self.cb_fx = ttk.Combobox(row, state='readonly', width=16)
            self.cb_fx.grid(row=0, column=3, padx=4)
            self.cb_fx.bind('<<ComboboxSelected>>', lambda e: self.on_pick_fx())
            ttk.Label(row, text="Hiệu ứng 2").grid(row=0, column=4, sticky='w', padx=(8, 0))
            self.cb_fx2 = ttk.Combobox(row, state='readonly', width=16)
            self.cb_fx2.grid(row=0, column=5, padx=4)
            self.cb_fx2.bind('<<ComboboxSelected>>', lambda e: self.on_pick_fx2())
            ttk.Button(row, text="...", width=3, command=self.browse_fx2).grid(row=0, column=6)

            ttk.Button(row, text="🎲 Đổi nền ngẫu nhiên", command=self.new_bg
                       ).grid(row=1, column=0, columnspan=2, sticky='w', pady=4)
            ttk.Button(row, text="🔍 Xem thử 1 khung đúng như render", command=self.exact_frame
                       ).grid(row=1, column=2, columnspan=2, sticky='w', pady=4)

            # --- phải: 4 tab theo thứ tự công việc
            nb = ttk.Notebook(top)
            nb.grid(row=0, column=1, sticky='new')
            tabs = [ttk.Frame(nb) for _ in range(5)]
            for t, name in zip(tabs, ("① Hàng đợi", "② Layer", "③ Key màu", "④ Render", "⑤ Hiệu ứng 2")):
                nb.add(t, text=f" {name} ")
            self.build_tab_queue(tabs[0])
            self.build_tab_layers(tabs[1])
            self.build_tab_key(tabs[2])
            self.build_tab_render(tabs[3])
            self.build_tab_fx2(tabs[4])
            self.vars['fx2_path'].trace_add('write', self.sync_fx2_selector)
            self.vars['fx2_enabled'].trace_add('write', self.sync_fx2_selector)
            self.sync_fx2_selector()

            # --- dưới: điều khiển render + log
            bot = self.batch_bottom = ttk.Frame(self)
            bot.grid(row=2, column=0, sticky='ew', padx=10, pady=(2, 10))
            bot.columnconfigure(3, weight=1)
            self.btn_render = ttk.Button(bot, text="▶  RENDER HÀNG ĐỢI", style='Accent.TButton',
                                         command=self.start_render, state='disabled')
            self.btn_render.grid(row=0, column=0, padx=(0, 6))
            self.btn_render_selected = ttk.Button(
                bot, command=lambda: self.start_render(selected_only=True), state='disabled')
            self.btn_render_selected.grid(row=0, column=1, padx=(0, 6))
            self.btn_stop = ttk.Button(bot, text="■ Dừng", command=self.stop_render, state='disabled')
            self.btn_stop.grid(row=0, column=2, padx=4)
            self.pbar = ttk.Progressbar(bot, maximum=100)
            self.pbar.grid(row=0, column=3, sticky='ew', padx=8)
            self.lbl_status = ttk.Label(bot, text="Sẵn sàng", width=46, anchor='e')
            self.lbl_status.grid(row=0, column=4)
            self.lbl_render_time = ttk.Label(bot, text="Thời gian render: chưa chạy", style='Muted.TLabel')
            self.lbl_render_time.grid(row=1, column=0, columnspan=5, sticky='w', pady=(5, 0))
            self.txt = tk.Text(bot, height=6, state='disabled', font=('Consolas', 9), bd=0)
            self.txt.grid(row=2, column=0, columnspan=5, sticky='ew', pady=(6, 0))

        # ---- tab 1: hàng đợi
        def build_tab_queue(self, tab):
            # Let the list shrink before the folder settings when the window is smaller.
            tab.rowconfigure(0, weight=1)
            tab.columnconfigure(0, weight=1)
            self.queue_title = " Hàng đợi thư mục nguồn (chạy lần lượt từ trên xuống) "
            fq = self.queue_frame = ttk.LabelFrame(tab, text=self.queue_title)
            fq.grid(row=0, column=0, sticky='nsew', padx=6, pady=6)
            fq.rowconfigure(0, weight=1)
            fq.columnconfigure(1, weight=1)
            self.tree = ttk.Treeview(fq, columns=('name', 'count', *TRIM_FIELDS, 'status'), show='headings',
                                     height=7, selectmode='extended')
            self.tree.heading('name', text='Thư mục')
            self.tree.heading('count', text='Video')
            self.tree.heading('trim_start', text='Cắt đầu (s)')
            self.tree.heading('trim_end', text='Cắt cuối (s)')
            self.tree.heading('status', text='Trạng thái')
            self.tree.column('name', width=140, minwidth=85)
            self.tree.column('count', width=46, minwidth=42, anchor='center', stretch=False)
            for key in TRIM_FIELDS:
                self.tree.column(key, width=80, minwidth=74, anchor='center', stretch=False)
            self.tree.column('status', width=124, minwidth=86)
            self.tree.grid(row=0, column=0, columnspan=5, sticky='nsew', padx=6, pady=6)
            self.tree.bind('<<TreeviewSelect>>', self.on_q_select)
            self.tree.bind('<Double-Button-1>', self.edit_trim_cell)
            self.tree.bind('<MouseWheel>', lambda e: self.finish_trim_edit())
            self.tree.bind('<Configure>', lambda e: self.finish_trim_edit())
            self.bind('<ButtonPress-1>', self.on_trim_click_outside, add='+')
            self.single_queue_buttons = []
            for i, (txt, cmd) in enumerate((("＋ Thêm thư mục", self.q_add_one),
                                            ("＋ Thêm các thư mục con", self.q_add_subs),
                                            ("－ Xoá", self.q_remove),
                                            ("↑", lambda: self.q_move(-1)),
                                            ("↓", lambda: self.q_move(+1)))):
                button = ttk.Button(fq, text=txt, command=cmd, width=(14, 22, 9, 3, 3)[i])
                button.grid(row=1, column=i, padx=3, pady=(0, 6))
                if i >= 2:
                    self.single_queue_buttons.append(button)
            ttk.Label(fq, style='Muted.TLabel', wraplength=480, justify='left',
                      text="Ctrl + nhấp để chọn từng thư mục, Shift + nhấp để chọn một dải. "
                           "Nhấp đúp vào số giây để sửa riêng. Enter để lưu, Esc để hủy."
                      ).grid(row=2, column=0, columnspan=5, sticky='w', padx=6, pady=(0, 6))

            fd = self.folder_paths_frame = ttk.LabelFrame(tab, text=" Thiết lập riêng cho thư mục nguồn đang chọn ")
            fd.grid(row=1, column=0, sticky='ew', padx=6, pady=6)
            self.path_row(fd, 0, "Thư mục video NỀN (random mỗi video)", 'bg_dir')
            self.path_row(fd, 1, "Thư mục HIỆU ỨNG phông xanh", 'fx_dir')
            self.path_row(fd, 2, "Nơi lưu RIÊNG của nguồn đang chọn (trống = nguồn/output)",
                          'out_dir')
            trim_row = ttk.Frame(fd)
            trim_row.grid(row=6, column=0, columnspan=2, sticky='ew', padx=4, pady=3)
            self.trim_mode_box = ttk.Frame(trim_row)
            self.trim_mode_box.pack(side='left')
            ttk.Label(self.trim_mode_box, text="Cắt video nguồn").pack(side='left', padx=(0, 10))
            self.cb_trim = ttk.Combobox(self.trim_mode_box, state='readonly', width=23, values=TRIM_CHOICES,
                                        textvariable=self.v('trim_mode', 's'))
            self.cb_trim.pack(side='left')
            self.cb_trim.bind('<<ComboboxSelected>>', self.restart_preview)
            self.btn_apply_selected = ttk.Button(trim_row, style='Accent.TButton',
                                                 command=lambda: self.apply_queue_trim(selected_only=True))
            self.btn_apply_trim = ttk.Button(trim_row, text='Áp dụng cho tất cả thư mục',
                                             command=self.apply_queue_trim)
            self.btn_apply_trim.pack(side='left', padx=(8, 0))
            fields = ttk.Frame(fd)
            fields.grid(row=7, column=0, columnspan=2, sticky='w', padx=4, pady=2)
            self.trim_entries = {}
            check = self.register(lambda text: bool(TRIM_INPUT.fullmatch(text)))
            for key, label in zip(TRIM_FIELDS, ('Cắt đầu (giây)', 'Cắt cuối (giây)')):
                ttk.Label(fields, text=label).pack(side='left', padx=(0, 5))
                var = self.v(key, 'seconds')
                entry = ttk.Entry(fields, width=9, textvariable=var, validate='key',
                                  validatecommand=(check, '%P'), invalidcommand=self.bell)
                entry.pack(side='left', padx=(0, 12))
                entry.bind('<FocusOut>', lambda event, k=key: self.normalize_seconds(event.widget, k))
                var.trace_add('write', self.trim_value_changed)
                self.trim_entries[key] = entry
            ttk.Label(fields, text='0 = giữ nguyên', style='Muted.TLabel').pack(side='left')
            self.vars['trim_mode'].trace_add('write', self.sync_trim_fields)
            self.sync_trim_fields()
            ttk.Checkbutton(fd, text="Bỏ qua video đã render xong (chạy lại không làm lại từ đầu)",
                            variable=self.v('skip_done', 'b')
                            ).grid(row=8, column=0, columnspan=2, sticky='w', padx=4, pady=4)

        def sync_trim_fields(self, *_):
            enabled = not self.rendering if self.group_editing else self.vars['trim_mode'].get() == TRIM_CUSTOM
            for entry in self.trim_entries.values():
                entry.state(['!disabled' if enabled else 'disabled'])
            can_apply = self.can_apply_queue_trim()
            self.btn_apply_trim.state(['!disabled' if can_apply else 'disabled'])
            self.btn_apply_selected.state(['!disabled' if can_apply and self.group_editing else 'disabled'])

        def can_apply_queue_trim(self):
            return (not self.rendering and self.pv_folder in self.queue
                    and (self.group_editing or self.vars['trim_mode'].get() == TRIM_CUSTOM))

        def apply_queue_trim(self, *, selected_only=False):
            if not self.finish_trim_edit() or not self.can_apply_queue_trim():
                return
            selected = [self.queue[i] for i in self.selected_indices()]
            if self.pv_folder not in selected or self.group_editing != (len(selected) > 1):
                return
            if selected_only and not self.group_editing:
                return
            targets = selected if selected_only else self.queue
            variables = self.group_trim_vars if self.group_editing else self.vars
            try:
                start, end = (variables[key].get() for key in TRIM_FIELDS)
                profiles = with_queue_trim(self.folder_settings, targets, start, end)
            except (ValueError, tk.TclError):
                messagebox.showerror('Không áp dụng được', 'Kiểm tra số giây cắt đầu và cuối.', parent=self)
                return
            if not self.persist_folder_settings(profiles=profiles):
                self.lbl_status.config(text='Chưa áp dụng cho hàng đợi')
                messagebox.showerror('Không lưu được thiết lập',
                                     'Không ghi được file cấu hình. Các thư mục khác vẫn giữ thiết lập cũ.',
                                     parent=self)
                return
            self.refresh_queue_trim()
            if self.group_editing:
                self.sync_preview_trim()
            message = f'Đã áp dụng cho {len(targets)} thư mục' + (' đã chọn' if selected_only else '')
            self.lbl_status.config(text=message)
            self.log(f'{message} • Cắt đầu {seconds_text(start)} giây, cuối {seconds_text(end)} giây')

        def normalize_seconds(self, entry, key):
            if entry.get() in ('', '.', ','):
                variables = self.group_trim_vars if self.group_editing else self.vars
                variables[key].set(0)

        def trim_value_changed(self, *_):
            if self._loading_folder_settings or self._applying_preset:
                return
            if self.vars['trim_mode'].get() != TRIM_CUSTOM:
                return
            self.pause_preview()
            self.gen['fx'] += 1
            self.preview_position = None
            self.t_var.set(0)
            self.layer_cache = self.layer_cache_key = None
            self.debounce('trim', self.refresh_all, 250)

        # ---- tab 2: layer
        def build_tab_layers(self, tab):
            fc = ttk.LabelFrame(tab, text=" Khung hình xuất ")
            fc.grid(row=0, column=0, sticky='ew', padx=6, pady=6)
            ttk.Label(fc, text="Kích thước").grid(row=0, column=0, sticky='w', padx=4)
            cbc = ttk.Combobox(fc, state='readonly', values=CANVAS_CHOICES, width=22,
                               textvariable=self.v('canvas', 's'))
            cbc.grid(row=0, column=1, sticky='w', pady=4)
            cbc.bind('<<ComboboxSelected>>', lambda e: self.on_canvas_change())
            ttk.Button(fc, text="Đặt lại layer đang chọn", command=self.reset_layer
                       ).grid(row=0, column=2, padx=10)
            self.lbl_folder_layers = ttk.Label(fc, text='Chọn thư mục trong Hàng đợi để chỉnh layer riêng',
                                               style='Muted.TLabel', wraplength=470)
            self.lbl_folder_layers.grid(row=1, column=0, columnspan=3, sticky='w', padx=4, pady=4)

            fb = ttk.LabelFrame(tab, text=" Nền ")
            fb.grid(row=1, column=0, sticky='ew', padx=6, pady=4)
            self.slider(fb, "Kích thước (zoom)", 'bg_scale', 100, 300, 'basepos', 0)
            self.slider(fb, "Lệch ngang", 'bg_ox', 0, 100, 'basepos', 1)
            self.slider(fb, "Lệch dọc", 'bg_oy', 0, 100, 'basepos', 2)
            self.slider(fb, "Độ mờ", 'bg_opacity', 0, 100, 'base', 3)
            self.slider(fb, "Gaussian Blur (mờ nền)", 'bg_blur', 0, 60, 'layer', 4, unit='px')

            fs = ttk.LabelFrame(tab, text=" Video nguồn ")
            fs.grid(row=2, column=0, sticky='ew', padx=6, pady=4)
            ttk.Label(fs, text="Cách đặt").grid(row=0, column=0, sticky='w', padx=4)
            cbm = ttk.Combobox(fs, state='readonly', values=SRC_MODES, width=22,
                               textvariable=self.v('src_mode', 's'))
            cbm.grid(row=0, column=1, sticky='w', pady=2)
            cbm.bind('<<ComboboxSelected>>', lambda e: self.on_change('layer'))
            self.slider(fs, "Kích thước", 'src_scale', 10, 300, 'basepos', 1)
            self.slider(fs, "Vị trí ngang X", 'src_cx', -50, 150, 'basepos', 2)
            self.slider(fs, "Vị trí dọc Y", 'src_cy', -50, 150, 'basepos', 3)
            self.slider(fs, "Độ mờ", 'src_opacity', 0, 100, 'base', 4)

            ff = ttk.LabelFrame(tab, text=" Hiệu ứng ")
            ff.grid(row=3, column=0, sticky='ew', padx=6, pady=4)
            self.slider(ff, "Kích thước", 'fx_scale', 10, 300, 'fx', 0)
            self.slider(ff, "Vị trí ngang X", 'fx_cx', -50, 150, 'pos', 1)
            self.slider(ff, "Vị trí dọc Y", 'fx_cy', -50, 150, 'pos', 2)
            self.slider(ff, "Độ mờ", 'fx_opacity', 0, 100, 'fx', 3)

        def build_tab_fx2(self, tab):
            panel = ttk.LabelFrame(tab, text=" Hiệu ứng 2 — nằm trên hiệu ứng 1 ")
            panel.pack(fill='x', padx=6, pady=6)
            ttk.Checkbutton(panel, text="Bật hiệu ứng thứ hai", variable=self.v('fx2_enabled', 'b'),
                            command=self.refresh_fx).grid(row=0, column=0, columnspan=3, sticky='w', padx=4, pady=6)
            entry = ttk.Entry(panel, textvariable=self.v('fx2_path', 's'), width=48)
            entry.grid(row=1, column=0, columnspan=2, sticky='ew', padx=4)
            entry.bind('<Return>', lambda e: self.refresh_fx())
            entry.bind('<FocusOut>', lambda e: self.refresh_fx())
            ttk.Button(panel, text="Chọn video", command=self.browse_fx2).grid(row=1, column=2, padx=4)
            for row, (label, key, lo, hi) in enumerate((
                    ('Kích thước', 'fx2_scale', 10, 300),
                    ('Vị trí ngang X', 'fx2_cx', -50, 150),
                    ('Vị trí dọc Y', 'fx2_cy', -50, 150),
                    ('Độ mờ', 'fx2_opacity', 0, 100)), 2):
                self.slider(panel, label, key, lo, hi, 'layer', row)
            ttk.Checkbutton(panel, text="Tự nhận nền xanh riêng cho hiệu ứng 2",
                            variable=self.v('fx2_auto_key', 'b'), command=self.refresh_fx
                            ).grid(row=6, column=0, columnspan=3, sticky='w', padx=4, pady=6)
            ttk.Label(panel, text="Màu nền thủ công").grid(row=7, column=0, sticky='w', padx=4)
            self.v('fx2_key_color', 's')
            ttk.Label(panel, textvariable=self.vars['fx2_key_color']).grid(row=7, column=1)
            ttk.Button(panel, text="Chọn màu", command=self.choose_fx2_color).grid(row=7, column=2)
            for row, (label, key, hi) in enumerate((
                    ('Lọc sai lệch màu nền', 'fx2_tolerance', 100),
                    ('Lọc nhiễu mờ', 'fx2_softness', 100),
                    ('Choke (co viền)', 'fx2_choke', 5),
                    ('Feather (mờ viền)', 'fx2_feather', 10)), 8):
                self.slider(panel, label, key, 0, hi, 'fx', row, unit='')
            ttk.Checkbutton(panel, text="Gỡ màu nền ở mép trong suốt",
                            variable=self.v('fx2_spill', 'b'), command=self.refresh_fx
                            ).grid(row=12, column=0, columnspan=3, sticky='w', padx=4)
            ttk.Label(panel, wraplength=470, justify='left', text=
                      "Chọn video thứ hai tại đây. Hiệu ứng 1 vẫn chọn như trước. "
                      "Cả hai tự lặp đến hết video nguồn. Thông số hiệu ứng 2 cũng lưu riêng theo thư mục. "
                      "Chọn Hiệu ứng 1 / Hiệu ứng 2 phía trên màn hình để kéo và zoom từng lớp. "
                      "GPU xử lý cả hai lớp khi bật xử lý GPU, Co viền và Feather bằng 0."
                      ).grid(row=13, column=0, columnspan=3, sticky='w', padx=4, pady=10)

        def sync_fx2_selector(self, *_):
            if not hasattr(self, 'cb_fx2') or 'fx2_enabled' not in self.vars:
                return
            paths = list(getattr(self, 'fx_files', []))
            selected = self.vars['fx2_path'].get().strip()
            if selected and selected not in paths:
                paths.append(selected)
            self.fx2_choices = {}
            for path in paths:
                label = os.path.basename(path)
                if label in self.fx2_choices:
                    label += ' (file riêng)'
                self.fx2_choices[label] = path
            self.cb_fx2['values'] = ['(Tắt)'] + list(self.fx2_choices) + ['(Chọn file khác...)']
            label = next((name for name, path in self.fx2_choices.items() if path == selected), '(Tắt)')
            self.cb_fx2.set(label if self.vars['fx2_enabled'].get() else '(Tắt)')

        def on_pick_fx2(self):
            label = self.cb_fx2.get()
            if label == '(Chọn file khác...)':
                self.browse_fx2()
                self.sync_fx2_selector()
                return
            if label == '(Tắt)':
                self.vars['fx2_enabled'].set(False)
            else:
                path = self.fx2_choices.get(label)
                if not path:
                    return
                self.vars['fx2_path'].set(path)
                self.vars['fx2_enabled'].set(True)
                self.active.set('fx2')
            self.refresh_fx()

        def browse_fx2(self):
            path = filedialog.askopenfilename(parent=self, title="Chọn video hiệu ứng thứ hai",
                filetypes=[('Video', ' '.join('*' + ext for ext in VIDEO_EXT)), ('Tất cả', '*.*')])
            if path:
                self.vars['fx2_path'].set(os.path.normpath(path))
                self.vars['fx2_enabled'].set(True)
                self.active.set('fx2')
                self.refresh_fx()

        def choose_fx2_color(self):
            color = colorchooser.askcolor(self.vars['fx2_key_color'].get(), parent=self)[1]
            if color:
                self.vars['fx2_key_color'].set(color)
                self.vars['fx2_auto_key'].set(False)
                self.refresh_fx()

        # ---- tab 3: key màu
        def build_tab_key(self, tab):
            fk = ttk.LabelFrame(tab, text=" Tách nền và giữ chi tiết hiệu ứng ")
            fk.grid(row=0, column=0, sticky='ew', padx=6, pady=6)
            kr = ttk.Frame(fk)
            kr.grid(row=0, column=0, columnspan=3, sticky='w', padx=4, pady=4)
            self.sw = tk.Label(kr, width=4, relief='solid', bd=1)
            self.sw.grid(row=0, column=0, padx=(0, 6))
            self.btn_pick = ttk.Button(kr, text="🎯 Hút màu (click vào hiệu ứng)",
                                       command=self.toggle_pick)
            self.btn_pick.grid(row=0, column=1, padx=2)
            ttk.Button(kr, text="Chọn màu...", command=self.choose_color).grid(row=0, column=2, padx=2)
            self.lbl_col = ttk.Label(kr, text='')
            self.lbl_col.grid(row=0, column=3, padx=6)
            self.v('key_color', 's')
            self.update_swatch()
            self.slider(fk, "Lọc sai lệch màu nền", 'tolerance', 0, 100, 'fx', 1, unit='')
            self.slider(fk, "Lọc nhiễu mờ", 'softness', 0, 100, 'fx', 2, unit='')
            self.slider(fk, "Choke (co viền)", 'choke', 0, 5, 'fx', 3, unit='px')
            self.slider(fk, "Feather (làm mờ viền)", 'feather', 0, 10, 'fx', 4, unit='px')
            ttk.Checkbutton(fk, text="Gỡ màu nền ở mép trong suốt (giữ màu hiệu ứng)", variable=self.v('spill', 'b'),
                            command=lambda: self.on_change('fx')
                            ).grid(row=5, column=0, columnspan=3, sticky='w', padx=4, pady=2)
            ttk.Label(fk, style='Muted.TLabel', justify='left', wraplength=470,
                      text="Mặc định tự nhận nền xanh. Hút màu thủ công sẽ tắt chế độ tự nhận. "
                           "Chọn vùng nền trống, tránh chấm vào hiệu ứng."
                      ).grid(row=6, column=0, columnspan=3, sticky='w', padx=4, pady=6)

            ttk.Checkbutton(fk, text="Tự nhận nền xanh riêng cho từng video",
                            variable=self.v('auto_key', 'b'), command=self.refresh_fx
                            ).grid(row=7, column=0, columnspan=2, sticky='w', padx=4)
            ttk.Button(fk, text="Đặt lại giữ màu", command=self.color_preset).grid(row=7, column=2)
            self.v('key_mode', 's')
            ttk.Label(fk, wraplength=470, justify='left', style='Muted.TLabel',
                      text="Giữ màu vàng, đỏ, tím, xanh lam và chữ đen. Không ép hiệu ứng thành trắng. "
                           "Để Co viền và Feather bằng 0 khi hiệu ứng có hạt nhỏ.").grid(row=8, column=0, columnspan=3, padx=4, pady=4)

            fe = ttk.LabelFrame(tab, text=" Chọn hiệu ứng khi render ")
            fe.grid(row=1, column=0, sticky='ew', padx=6, pady=6)
            ttk.Radiobutton(fe, text="Random hiệu ứng cho mỗi video", value=True,
                            variable=self.v('fx_random', 'b')).grid(row=0, column=0, sticky='w', padx=4)
            ttk.Radiobutton(fe, text="Dùng hiệu ứng đang chọn ở màn hình xem trước", value=False,
                            variable=self.vars['fx_random']).grid(row=1, column=0, sticky='w', padx=4)
            self.v('fx_selected', 's')

        # ---- tab 4: render
        def build_tab_render(self, tab):
            fh = ttk.LabelFrame(tab, text=" Tốc độ render ")
            fh.grid(row=0, column=0, sticky='ew', padx=6, pady=6)
            ttk.Label(fh, text="Encoder").grid(row=0, column=0, sticky='w', padx=4, pady=3)
            ttk.Combobox(fh, state='readonly', values=list(ENC_LABELS), width=24,
                         textvariable=self.v('encoder', 's')).grid(row=0, column=1, sticky='w')
            ttk.Label(fh, text="Chế độ").grid(row=1, column=0, sticky='w', padx=4, pady=3)
            ttk.Combobox(fh, state='readonly', values=list(SPEED_LABELS), width=24,
                         textvariable=self.v('speed', 's')).grid(row=1, column=1, sticky='w')
            ttk.Label(fh, text="Số video chạy đồng thời tối đa").grid(row=2, column=0, sticky='w', padx=4, pady=3)
            ttk.Spinbox(fh, from_=1, to=8, width=5, textvariable=self.v('workers', 'i')
                        ).grid(row=2, column=1, sticky='w')
            self.worker_limit = max(1, min(8, int(self.vars['workers'].get())))
            self.vars['workers'].trace_add('write', self.worker_limit_changed)
            ttk.Checkbutton(fh, text="Cho phép giải mã bằng GPU", variable=self.v('hwdec', 'b')
                            ).grid(row=3, column=0, columnspan=2, sticky='w', padx=4, pady=3)
            ttk.Label(fh, style='Muted.TLabel', justify='left', wraplength=470,
                      text="Video trong cùng 1 thư mục chạy song song; thư mục trong hàng đợi chạy lần "
                           "lượt. GPU lỗi thì tool tự thử lại bằng CPU. Nếu hình bị vỡ, đổi sang 'Cân bằng'."
                      ).grid(row=4, column=0, columnspan=2, sticky='w', padx=4, pady=6)

            ttk.Button(fh, text="Kiểm tra lại GPU", command=self.redetect_gpu
                       ).grid(row=5, column=0, columnspan=2, sticky='w', padx=4, pady=4)
            ttk.Checkbutton(fh, text="Tự tối ưu trong giới hạn số video đã chọn",
                            variable=self.v('auto_resources', 'b')
                            ).grid(row=6, column=0, columnspan=2, sticky='w', padx=4, pady=4)
            ttk.Label(fh, style='Muted.TLabel', wraplength=470, justify='left',
                      text="Nhanh nhất tăng tốc hút màu và Gaussian Blur. "
                           "Cân bằng giữ blur ở độ phân giải đầy đủ. Chính xác dùng cách hút màu cũ."
                      ).grid(row=7, column=0, columnspan=2, sticky='w', padx=4, pady=4)
            ttk.Checkbutton(fh, text="Hút màu, blur và ghép layer bằng GPU",
                            variable=self.v('gpu_processing', 'b')
                            ).grid(row=8, column=0, columnspan=2, sticky='w', padx=4, pady=4)
            ttk.Checkbutton(fh, text="Nền 360p: nhanh nhất, giữ nguyên video nguồn/đầu ra",
                            variable=self.v('bg_proxy', 'b')
                            ).grid(row=9, column=0, columnspan=2, sticky='w', padx=4, pady=4)
            ttk.Label(fh, wraplength=470, justify='left', style='Muted.TLabel',
                      text="Nền 4K/8K được tạo bản nhỏ một lần rồi dùng lại. File nền gốc không bị sửa."
                      ).grid(row=10, column=0, columnspan=2, sticky='w', padx=4, pady=4)
            self.lbl_concurrency = ttk.Label(fh, text='Đang xử lý: 0 video', wraplength=470)
            self.lbl_concurrency.grid(row=11, column=0, columnspan=2, sticky='w', padx=4, pady=4)
            ttk.Label(fh, text='Giảm số video khi đang chạy: chờ các video dư hoàn tất, không hủy phần đang làm.',
                      wraplength=470, style='Muted.TLabel').grid(row=12, column=0, columnspan=2, sticky='w', padx=4)

        def worker_limit_changed(self, *_):
            try:
                value = int(self.vars['workers'].get())
                if 1 <= value <= 8:
                    self.worker_limit = value
                    if hasattr(self, 'lbl_concurrency'):
                        count = getattr(self, 'active_jobs', 0)
                        text = f'Đang xử lý: {count} video / giới hạn {value}'
                        if count > value:
                            text += ' — chờ video dư hoàn tất'
                        self.lbl_concurrency.config(text=text)
            except (ValueError, tk.TclError):
                pass

        # ---- widget helpers
        def slider(self, parent, text, key, lo, hi, kind, row, unit='%'):
            ttk.Label(parent, text=text).grid(row=row, column=0, sticky='w', padx=4, pady=1)
            if key not in self.vars:
                self.v(key, 'i')
            sc = tk.Scale(parent, from_=lo, to=hi, orient='horizontal', variable=self.vars[key],
                          length=230, showvalue=False, width=12, sliderlength=16, bd=0,
                          resolution=0.1 if key.startswith(('bg_', 'src_', 'fx_', 'fx2_')) else 1,
                          highlightthickness=0, command=lambda val, k=kind, name=key: self.on_change('layer' if name.startswith(('bg_', 'src_', 'fx_', 'fx2_')) else k))
            sc.grid(row=row, column=1, sticky='ew', padx=4)
            lb = ttk.Label(parent, width=6, anchor='e')
            lb.grid(row=row, column=2, padx=(0, 6))

            def upd(*_):
                try:
                    lb.config(text=f"{self.vars[key].get():g}{unit}")
                except tk.TclError:
                    pass
            self.vars[key].trace_add('write', upd)
            upd()
            self.scales.append(sc)

        def path_row(self, parent, row, label, key):
            ttk.Label(parent, text=label, wraplength=470, justify='left'
                      ).grid(row=row * 2, column=0, columnspan=2, sticky='w', padx=4, pady=(4, 0))
            e = ttk.Entry(parent, width=46, textvariable=self.v(key, 's'))
            e.grid(row=row * 2 + 1, column=0, padx=4, pady=(0, 2))
            e.bind('<Return>', lambda ev: self.reload_dirs())
            e.bind('<FocusOut>', lambda ev: self.reload_dirs())
            ttk.Button(parent, text="...", width=3,
                       command=lambda: self.browse(key)).grid(row=row * 2 + 1, column=1, padx=2)

        def browse(self, key):
            d = filedialog.askdirectory(initialdir=self.vars[key].get() or None)
            if d:
                self.vars[key].set(os.path.normpath(d))
                self.reload_dirs()

        # ---------------- giao diện sáng / tối -----------------
        def toggle_theme(self):
            self.apply_theme('light' if self.theme == 'dark' else 'dark')

        def apply_theme(self, mode):
            c = THEMES[mode]
            self.theme = mode
            self.cfg['theme'] = mode
            st = self.style
            bold = ui_font(10, 'bold')
            self.configure(bg=c['bg'])
            st.configure('.', background=c['bg'], foreground=c['fg'], fieldbackground=c['field'],
                         bordercolor=c['border'], lightcolor=c['bg'], darkcolor=c['bg'],
                         troughcolor=c['trough'], focuscolor=c['accent'], insertcolor=c['fg'])
            st.configure('TFrame', background=c['bg'])
            st.configure('TLabel', background=c['bg'], foreground=c['fg'])
            st.configure('Muted.TLabel', background=c['bg'], foreground=c['muted'])
            st.configure('TLabelframe', background=c['bg'], bordercolor=c['border'])
            st.configure('TLabelframe.Label', background=c['bg'], foreground=c['accent'], font=bold)
            st.configure('TButton', background=c['panel'], foreground=c['fg'],
                         bordercolor=c['border'], padding=5)
            st.map('TButton', background=[('active', c['sel']), ('disabled', c['trough'])],
                   foreground=[('disabled', c['muted'])])
            st.configure('Accent.TButton', background=c['accent'], foreground='#ffffff',
                         font=ui_font(10, 'bold'), padding=7)
            st.map('Accent.TButton', background=[('active', c['accent']), ('disabled', c['trough'])],
                   foreground=[('disabled', c['muted'])])
            for w in ('TCheckbutton', 'TRadiobutton'):
                st.configure(w, background=c['bg'], foreground=c['fg'], indicatorcolor=c['field'])
                st.map(w, background=[('active', c['bg'])], indicatorcolor=[('selected', c['accent'])])
            st.configure('TNotebook', background=c['bg'], bordercolor=c['border'])
            st.configure('TNotebook.Tab', background=c['panel'], foreground=c['fg'], padding=(12, 6))
            st.map('TNotebook.Tab', background=[('selected', c['accent'])],
                   foreground=[('selected', '#ffffff')])
            st.configure('TEntry', fieldbackground=c['field'], foreground=c['fg'])
            st.configure('TSpinbox', fieldbackground=c['field'], foreground=c['fg'],
                         background=c['panel'], arrowcolor=c['fg'])
            st.configure('TCombobox', fieldbackground=c['field'], background=c['panel'],
                         foreground=c['fg'], arrowcolor=c['fg'])
            st.map('TCombobox', fieldbackground=[('readonly', c['field'])],
                   foreground=[('readonly', c['fg'])],
                   selectbackground=[('readonly', c['field'])],
                   selectforeground=[('readonly', c['fg'])])
            st.configure('Treeview', background=c['field'], fieldbackground=c['field'],
                         foreground=c['fg'], rowheight=24, bordercolor=c['border'])
            st.map('Treeview', background=[('selected', c['sel'])],
                   foreground=[('selected', c['fg'])])
            st.configure('Treeview.Heading', background=c['panel'], foreground=c['fg'], font=bold)
            st.configure('Horizontal.TProgressbar', background=c['accent'], troughcolor=c['trough'],
                         bordercolor=c['border'])
            self.option_add('*TCombobox*Listbox.background', c['field'])
            self.option_add('*TCombobox*Listbox.foreground', c['fg'])
            self.option_add('*TCombobox*Listbox.selectBackground', c['sel'])
            self.option_add('*TCombobox*Listbox.selectForeground', c['fg'])
            for s in self.scales:
                s.configure(bg=c['bg'], fg=c['fg'], troughcolor=c['trough'],
                            activebackground=c['accent'], highlightbackground=c['bg'])
            self.cv.configure(bg=c['canvas'])
            self.txt.configure(bg=c['textbg'], fg=c['fg'], insertbackground=c['fg'])
            self.tree.tag_configure('run', foreground=c['accent'])
            self.tree.tag_configure('ok', foreground=c['ok'])
            self.tree.tag_configure('err', foreground=c['err'])
            self.sw.configure(highlightbackground=c['border'])
            self.btn_theme.config(text="☀ Sáng" if mode == 'dark' else "🌙 Tối")
            if self.story_mode:
                self.story.show(c)

        # ---------------- hàng đợi -----------------
        def edit_trim_cell(self, event):
            if self.rendering or event.state & 0x0005 or self.tree.identify_region(event.x, event.y) != 'cell':
                return
            row = self.tree.identify_row(event.y)
            column = self.tree.identify_column(event.x)
            if not row or not column:
                return
            field = self.tree.column(column, 'id')
            if field not in TRIM_FIELDS:
                return
            if not self.finish_trim_edit():
                return 'break'
            folder = self.queue[int(row)]
            self.tree.selection_set(row)
            self.tree.focus(row)
            self.on_q_select()
            bounds = self.tree.bbox(row, field)
            if not bounds:
                return 'break'
            profile = self.folder_settings[folder_identity(folder)]
            entry = ttk.Entry(self.tree, justify='center', exportselection=False)
            # Keep a separate draft: Escape must not touch the folder or the preview.
            if profile['trim_mode'] == TRIM_KEEP:
                self.lbl_status.config(text='Nhập số để chuyển sang tự cắt đầu và cuối')
            else:
                entry.insert(0, self.tree.set(row, field))
            self.trim_editor = (entry, folder, field)
            x, y, w, h = bounds
            entry.place(x=x, y=y, width=w, height=h)
            entry.bind('<Return>', self.trim_edit_key)
            entry.bind('<KP_Enter>', self.trim_edit_key)
            entry.bind('<Escape>', self.trim_edit_key)
            entry.bind('<FocusOut>', self.trim_edit_focus_out)
            entry.focus_set()
            entry.selection_range(0, 'end')
            entry.icursor('end')
            return 'break'

        def on_trim_click_outside(self, event):
            if self.trim_editor and event.widget is not self.trim_editor[0]:
                self.finish_trim_edit()

        def trim_edit_focus_out(self, event):
            if self.trim_editor and event.widget is self.trim_editor[0]:
                self.finish_trim_edit()

        def trim_edit_key(self, event):
            self.finish_trim_edit(cancel=event.keysym == 'Escape')
            self.tree.focus_set()
            return 'break'

        def finish_trim_edit(self, *, cancel=False):
            if self.trim_editor is None:
                return True
            entry, folder, field = self.trim_editor
            self.trim_editor = None  # Destroying a focused editor can generate FocusOut.
            text = entry.get()
            entry.destroy()
            if self.rendering or folder not in self.queue:
                return True
            key = folder_identity(folder)
            profile = self.folder_settings[key]
            if profile['trim_mode'] == TRIM_KEEP:
                self.lbl_status.config(text='Sẵn sàng')
            if cancel:
                return True
            try:
                pair = edited_trim_pair(profile, field, text)
            except ValueError as exc:
                self.bell()
                self.lbl_status.config(text=str(exc))
                return False
            if pair is None:
                return True
            updated = with_queue_trim(self.folder_settings, [folder], *pair)
            if not self.persist_folder_settings(profiles=updated):
                self.lbl_status.config(text='Không lưu được. Đã giữ số giây cũ.')
                self.bell()
                return False
            self.refresh_queue_trim(key)
            if self.pv_folder and folder_identity(self.pv_folder) == key:
                self.sync_preview_trim()
            self.lbl_status.config(text='Đã lưu • ' + trim_label(updated[key]))
            return True

        def sync_preview_trim(self):
            # Keep the per-folder controls in step with the saved values. Otherwise
            # switching folders would autosave stale values over a successful edit.
            profile = self.folder_settings[folder_identity(self.pv_folder)]
            self._loading_folder_settings = True
            try:
                for name in ('trim_mode', *TRIM_FIELDS):
                    self.vars[name].set(profile[name])
            finally:
                self._loading_folder_settings = False
            self.restart_preview()

        def q_add(self, paths):
            if self.rendering or not self.finish_trim_edit():
                return
            added = 0
            self.capture_folder_settings()
            initial = visual_settings(self.get_params())
            initial['out_dir'] = ''  # New sources get their own output folder, never inherit A's destination.
            for pth in paths:
                n = os.path.normpath(pth)
                if n not in self.queue:
                    self.queue.append(n)
                    self.folder_settings.setdefault(folder_identity(n), dict(initial))
                    added += 1
            self.refresh_queue()
            self.persist_folder_settings()
            if added:
                self.log(f"Đã thêm {added} thư mục vào hàng đợi")

        def q_add_one(self):
            d = filedialog.askdirectory(title="Chọn thư mục video nguồn")
            if d:
                self.q_add([d])

        def q_add_subs(self):
            parent = filedialog.askdirectory(title="Chọn thư mục cha (chứa nhiều thư mục con)")
            if not parent:
                return
            subs = []
            for n in sorted(os.listdir(parent), key=natural_key):
                full = os.path.join(parent, n)
                if os.path.isdir(full) and n.lower() != 'output' and list_videos(full):
                    subs.append(full)
            if not subs:
                messagebox.showinfo("Không có gì để thêm", "Không thấy thư mục con nào chứa video.")
                return
            self.q_add(subs)

        def selected_indices(self):
            return [int(row) for row in self.tree.selection() if int(row) < len(self.queue)]

        def q_selected(self):
            rows = self.selected_indices()
            return rows[0] if len(rows) == 1 else None

        def q_remove(self):
            i = self.q_selected()
            if self.rendering or i is None or not self.finish_trim_edit():
                return
            self.capture_folder_settings()
            self.qstatus.pop(self.queue[i], None)
            del self.queue[i]
            self.refresh_queue(select=min(i, len(self.queue) - 1))
            self.persist_folder_settings()

        def q_move(self, d):
            i = self.q_selected()
            if self.rendering or i is None or not (0 <= i + d < len(self.queue)):
                return
            if not self.finish_trim_edit():
                return
            self.capture_folder_settings()
            self.queue[i], self.queue[i + d] = self.queue[i + d], self.queue[i]
            self.refresh_queue(select=i + d)
            self.persist_folder_settings()

        def refresh_queue(self, select=None):
            selected = self.selected_indices() if select is None else []
            focus = self.tree.focus()
            self.tree.delete(*self.tree.get_children())
            for i, f in enumerate(self.queue):
                st = self.qstatus.get(f, 'Chờ')
                tag = 'run' if st.startswith('Đang') else 'ok' if st.startswith('Xong') else \
                    'err' if st.startswith(('Lỗi', 'Đã dừng')) else ''
                cuts = queue_trim_values(self.folder_settings.get(folder_identity(f), {}))
                self.tree.insert('', 'end', iid=str(i), tags=(tag,),
                                 values=(folder_label(f), len(list_videos(f)), *cuts, st))
            if self.queue:
                if not selected:
                    selected = [0 if select is None else clamp(select, 0, len(self.queue) - 1)]
                rows = [str(i) for i in selected]
                self.tree.focus(focus if focus in rows else rows[0])
                self.tree.selection_set(*rows)
            self.on_q_select()

        def refresh_queue_trim(self, changed_key=None):
            # Keep the current selection, scroll position, counts and status untouched.
            for i, folder in enumerate(self.queue):
                key = folder_identity(folder)
                if changed_key is not None and changed_key != key:
                    continue
                cuts = queue_trim_values(self.folder_settings.get(key, {}))
                for field, value in zip(TRIM_FIELDS, cuts):
                    self.tree.set(str(i), field, value)

        def set_rendering(self, active):
            # While rendering, the columns describe the same snapshot as the worker.
            self.rendering = active
            self.story_mode_btn.config(state='disabled' if active else 'normal')
            self.batch_mode_btn.config(state='disabled' if active else 'normal')
            self.refresh_queue_trim()
            self.sync_queue_selection()

        def set_qstatus(self, folder, text):
            def f():
                self.qstatus[folder] = text
                if folder in self.queue:
                    i = self.queue.index(folder)
                    if self.tree.exists(str(i)):
                        tag = 'run' if text.startswith('Đang') else 'ok' if text.startswith('Xong') \
                            else 'err' if text.startswith(('Lỗi', 'Đã dừng')) else ''
                        self.tree.item(str(i), tags=(tag,))
                        self.tree.set(str(i), 'status', text)
            self.post(f)

        def on_q_select(self, e=None):
            rows = self.selected_indices()
            selected = [self.queue[i] for i in rows]
            if self.pv_folder not in selected:
                anchor = self.tree.focus()
                folder = self.queue[int(anchor)] if anchor and int(anchor) in rows else next(iter(selected), None)
                self.set_preview_folder(folder)
            self.sync_queue_selection()

        def sync_queue_selection(self):
            count = len(self.selected_indices())
            self.sync_render_buttons()
            group = count > 1
            if group != self.group_editing:
                self.group_editing = group
                if group:
                    # Draft values never trigger the regular per-folder autosave.
                    # Keep them while Ctrl/Shift changes the members of the group.
                    profile = self.folder_settings[folder_identity(self.pv_folder)]
                    for name, value in zip(TRIM_FIELDS, active_trim_pair(profile)):
                        self.group_trim_vars[name].set(value)
                    self.trim_mode_box.pack_forget()
                    self.btn_apply_selected.pack(side='left', before=self.btn_apply_trim)
                else:
                    self.btn_apply_selected.pack_forget()
                    self.trim_mode_box.pack(side='left', before=self.btn_apply_trim)
                variables = self.group_trim_vars if group else self.vars
                for key, entry in self.trim_entries.items():
                    entry.configure(textvariable=variables[key])
            self.btn_apply_selected.config(text=f'Áp dụng cho {count} thư mục đã chọn')
            for button in self.single_queue_buttons:
                button.state(['!disabled' if count == 1 and not self.rendering else 'disabled'])
            title = self.queue_title
            if self.rendering:
                title = ' Hàng đợi • Thời gian cắt của lần render đang chạy '
            elif group:
                title = f' Hàng đợi • Đã chọn {count}/{len(self.queue)} thư mục '
            self.queue_frame.config(text=title)
            self.sync_trim_fields()

        def sync_render_buttons(self):
            count = len(self.selected_indices())
            ready = not self.rendering and not self.enc_detecting
            self.btn_render.config(state='normal' if ready else 'disabled')
            self.btn_render_selected.config(
                text=f'▶  RENDER {count} THƯ MỤC ĐÃ CHỌN',
                state='normal' if ready and count else 'disabled')
            self.btn_stop.config(state='normal' if self.rendering else 'disabled')

        def set_preview_folder(self, folder):
            if folder and self.pv_folder and folder_identity(folder) == folder_identity(self.pv_folder):
                return
            self.finish_trim_edit()
            self.capture_folder_settings(persist=True)
            self.pause_preview()
            for timer in self.timers.values():
                self.after_cancel(timer)
            self.timers.clear()
            self.gen['fx'] += 1
            self.layer_cache = self.layer_cache_key = None
            self.preview_position = None
            self.pick_mode = self.pick_ready = False
            self.cv.config(cursor='')
            self.btn_pick.config(text='🎯 Hút màu (click vào hiệu ứng)')
            self.pv_folder = folder
            if folder:
                key = folder_identity(folder)
                values = self.folder_settings.setdefault(key, visual_settings(self.get_params()))
                self._loading_folder_settings = True
                try:
                    for name,value in values.items():
                        if name in self.vars:
                            self.vars[name].set(value)
                    self.update_idletasks()
                finally:
                    self._loading_folder_settings = False
                self.lbl_folder_layers.config(text='Tự lưu nơi xuất và hiệu ứng riêng: ' + folder_label(folder))
            else:
                self.lbl_folder_layers.config(text='Chọn thư mục trong Hàng đợi để chỉnh layer riêng')
            self.PW, self.PH = self.calc_preview_size()
            self.cv.config(width=self.PW, height=self.PH)
            self.update_swatch()
            self.folder_paths_frame.config(text=' Thiết lập riêng: ' + (folder_label(folder) if folder else 'chưa chọn nguồn') + ' ')
            self.bg_files = list_videos(self.vars['bg_dir'].get())
            self.fx_files = list_videos(self.vars['fx_dir'].get())
            self.cb_fx['values'] = [os.path.basename(path) for path in self.fx_files]
            self.sync_fx2_selector()
            if self.pv_bg not in self.bg_files:
                self.pv_bg = random.choice(self.bg_files) if self.bg_files else None
            effect_name = self.vars['fx_selected'].get()
            names_fx = [os.path.basename(path) for path in self.fx_files]
            selected_effect = effect_name if effect_name in names_fx else (names_fx[0] if names_fx else '')
            self.cb_fx.set(selected_effect)
            if names_fx and selected_effect != effect_name:
                self.vars['fx_selected'].set(selected_effect)
            self.src_files = list_videos(folder) if folder else []
            names = [os.path.basename(f) for f in self.src_files]
            self.cb_src['values'] = names
            if names:
                self.cb_src.current(0)
            else:
                self.cb_src.set('')
            self.refresh_all()

        # ---------------- thư mục nền / hiệu ứng -----------------
        def reload_dirs(self):
            p = self.get_params()
            self.bg_files = list_videos(p['bg_dir'])
            self.fx_files = list_videos(p['fx_dir'])
            self.sync_fx2_selector()
            names = [os.path.basename(f) for f in self.fx_files]
            self.cb_fx['values'] = names
            sel = self.vars['fx_selected'].get()
            if names:
                self.cb_fx.current(names.index(sel) if sel in names else 0)
            if not names:
                self.cb_fx.set('')
            elif self.vars['fx_selected'].get() != self.cb_fx.get():
                self.vars['fx_selected'].set(self.cb_fx.get())
            if self.bg_files and (self.pv_bg not in self.bg_files):
                self.pv_bg = random.choice(self.bg_files)
            if not self.bg_files:
                self.pv_bg = None
            self.log(f"Nền: {len(self.bg_files)} video • Hiệu ứng: {len(self.fx_files)} video • "
                     f"Hàng đợi: {len(self.queue)} thư mục")
            self.refresh_all()

        def cur(self, combo, files):
            n = combo.get()
            for f in files:
                if os.path.basename(f) == n:
                    return f
            return None

        def new_bg(self):
            if len(self.bg_files) > 1:
                self.pv_bg = random.choice([b for b in self.bg_files if b != self.pv_bg])
            self.refresh_base()

        def on_pick_fx(self):
            self.vars['fx_selected'].set(self.cb_fx.get())
            self.vars['fx_random'].set(False)
            self.active.set('fx')
            self.refresh_fx()

        # ---------------- xem trước -----------------
        def calc_preview_size(self):
            W, H = parse_canvas(self.vars['canvas'].get() if 'canvas' in self.vars
                                else self.cfg['canvas'])
            k = min(self.PW_MAX / W, self.PH_MAX / H)
            return max(2, int(W * k) // 2 * 2), max(2, int(H * k) // 2 * 2)

        def on_canvas_change(self):
            self.PW, self.PH = self.calc_preview_size()
            self.cv.config(width=self.PW, height=self.PH)
            self.refresh_all()

        def cur_time(self):
            if self.preview_position is not None:
                return min(self.preview_position, self.preview_duration())
            return (self.t_var.get() / 1000.0) * self.preview_duration()

        def on_change(self, kind):
            if self._applying_preset or self._loading_folder_settings:
                return
            self.pause_preview()
            if kind in ('layer', 'pos', 'basepos', 'base'):
                self.layer_changed()
            else:
                self.gen['fx'] += 1
                self.layer_cache_key = None
                self.debounce('fx', self.refresh_fx)

        def layer_changed(self):
            self.gen['fx'] += 1  # Never apply a render made before this movement.
            self.throttle('live_layer', self.draw_live_layers, 16)
            self.debounce('layer_commit', self.refresh_fx, 350)

        def draw_live_layers(self):
            if Image is None or not self.layer_cache or self.pick_mode or self.playing:
                self.update_box()
                return
            identity = (self.pv_bg, self.cur(self.cb_src, self.src_files), self.cur(self.cb_fx, self.fx_files))
            if (not self.layer_cache_key or self.layer_cache_key[:3] != identity
                    or abs(self.layer_cache_key[3] - self.cur_time()) > 0.001
                    or self.layer_cache_key[4:6] != (self.PW, self.PH)):
                self.update_box()
                return
            p = self.get_params()
            W, H = self.PW, self.PH
            canvas = Image.new('RGBA', (W, H), (0, 0, 0, 255))
            for layer in ('bg', 'src', 'fx', 'fx2'):
                im = self.layer_cache.get(layer)
                if im is None:
                    continue
                if layer == 'bg':
                    sw, sh = bg_size(p, W, H, im.size)
                    x, y = -(sw-W)*p['bg_ox']/100, -(sh-H)*p['bg_oy']/100
                elif layer == 'src':
                    sw, sh = src_size(p, W, H, im.size)
                    x, y = W*p['src_cx']/100-sw/2, H*p['src_cy']/100-sh/2
                else:
                    if layer == 'fx2' and not second_effect(p):
                        continue
                    q = second_params(p) if layer == 'fx2' else p
                    sw = fx_width(q, W)
                    sh = sw*im.height/im.width
                    x, y = W*q['fx_cx']/100-sw/2, H*q['fx_cy']/100-sh/2
                # Transform only the visible canvas region, avoiding huge zoom buffers.
                tile = im.transform((W,H), Image.Transform.AFFINE,
                                    (im.width/sw, 0, -x*im.width/sw,
                                     0, im.height/sh, -y*im.height/sh),
                                    resample=Image.Resampling.BILINEAR)
                if layer == 'bg':
                    sigma = background_blur_sigma(p, W)
                    if sigma > 0:
                        tile = tile.convert('RGB').filter(ImageFilter.GaussianBlur(sigma)).convert('RGBA')
                opacity = p[layer+'_opacity']/100
                if opacity < 1:
                    tile.putalpha(tile.getchannel('A').point(lambda v: round(v*opacity)))
                canvas.alpha_composite(tile)
            self.img_base = ImageTk.PhotoImage(canvas.convert('RGB'), master=self)
            self.cv.itemconfig(self.it_base, image=self.img_base)
            self.cv.itemconfig(self.it_fx, state='hidden')
            self.cv.itemconfig(self.it_msg, text='')
            self.update_box()

        def restart_preview(self, event=None):
            self.pause_preview()
            self.preview_position = None
            self.t_var.set(0)
            self.layer_cache = self.layer_cache_key = None
            self.refresh_all()

        def refresh_all(self):
            self.refresh_base()

        def refresh_base(self):
            for key, path in (('bg', self.pv_bg), ('src', self.cur(self.cb_src, self.src_files))):
                info = probe(path) if path else {}
                self.dims[key] = (info.get('w', 0), info.get('h', 0))
            self.refresh_fx()

        def set_base(self, png, err, g, dims):
            if g != self.gen['base']:
                return
            self.dims = dims
            if png:
                self.img_base = tk.PhotoImage(data=base64.b64encode(png))
                self.cv.itemconfig(self.it_base, image=self.img_base)
                self.cv.itemconfig(self.it_msg, text='')
            else:
                self.cv.itemconfig(self.it_msg, text="Không dựng được khung nền/nguồn.\n" + err[-160:])
            self.cv.tag_raise(self.it_fx)
            self.cv.tag_raise(self.it_box)
            self.cv.tag_raise(self.it_msg)
            self.update_box()

        def refresh_fx(self):
            self.pause_preview()
            self.gen['fx'] += 1
            if self.preview_duration() <= 0:
                self.preview_pending = self.pick_ready = False
                self.layer_cache = self.layer_cache_key = None
                self.cv.itemconfig(self.it_base, image='')
                self.cv.itemconfig(self.it_fx, state='hidden')
                self.cv.coords(self.it_box, 0, 0, 0, 0)
                self.cv.itemconfig(self.it_msg, text=short_source_message(self.get_params()), width=self.PW-20)
                self.update_time_label(0)
                return
            if self.preview_busy:
                self.preview_pending = True
                return
            self.preview_busy = True
            self.pick_ready = False
            p = self.get_params()
            fx = self.cur(self.cb_fx, self.fx_files)
            t, PW, raw = self.cur_time(), self.PW, self.pick_mode
            PH, bg, src = self.PH, self.pv_bg, self.cur(self.cb_src, self.src_files)
            self.update_time_label(t)
            self.gen['fx'] += 1
            g = self.gen['fx']

            cache_key = (bg, src, fx, round(t, 4), PW, PH, raw, p['trim_mode'],
                         p['trim_start'], p['trim_end'],
                         tuple((k,p.get(k)) for k in ('auto_key','tolerance','softness','choke','feather','spill') + (() if p.get('auto_key') else ('key_color',))),
                         tuple((k, p.get(k)) for k in DEFAULTS if k.startswith('fx2_')))
            old_cache = self.layer_cache if cache_key == self.layer_cache_key else None

            def work():
                try:
                    cache = old_cache
                    if Image is not None and not raw and cache is None:
                        cache = {}
                        for layer, path in (('bg', bg), ('src', src)):
                            seek = _seek_source(p, path, t) if layer == 'src' else _seek_in(path, t)
                            cmd = _pv_base() + seek + ['-vf',
                                'scale=1520:860:force_original_aspect_ratio=decrease'] + PNG_OUT
                            data, error = _run_png(cmd)
                            if not data:
                                raise RuntimeError(error)
                            cache[layer] = Image.open(io.BytesIO(data)).convert('RGBA')
                        neutral = dict(p, fx_scale=100, fx_opacity=100)
                        data, error = grab_fx(neutral, fx, t, PW, False)
                        if data:
                            cache['fx'] = Image.open(io.BytesIO(data)).convert('RGBA')
                        elif fx:
                            raise RuntimeError(error)
                    if cache is not None and not raw and second_effect(p) and 'fx2' not in cache:
                        neutral2 = dict(second_params(p), fx_scale=100, fx_opacity=100)
                        data2, error2 = grab_fx(neutral2, second_effect(p), t, PW, False)
                        if not data2:
                            raise RuntimeError(error2)
                        cache['fx2'] = Image.open(io.BytesIO(data2)).convert('RGBA')
                    png, err = grab_fx(p, fx, t, PW, raw) if raw or Image is None else (None, '')
                    full, full_err = grab_full(p, bg, src, None if raw else fx, t, PW, PH)
                    color = effect_params(p, fx)['key_color'] if fx and not raw else p['key_color']
                    self.post(lambda: self.finish_preview(png, err, full, full_err, g, raw, color, cache, cache_key))
                except Exception as exc:
                    self.post(lambda error=str(exc): self.finish_preview(None, error, None, error, g, raw, p['key_color'], None, cache_key))
            threading.Thread(target=work, daemon=True).start()

        def finish_preview(self, png, err, full, full_err, g, raw, color, cache, cache_key):
            self.preview_busy = False
            if g == self.gen['fx']:
                if cache is not None and not raw:
                    self.layer_cache, self.layer_cache_key = cache, cache_key
                self.set_preview(png, err, full, full_err, g, raw, color)
            if self.preview_pending:
                self.preview_pending = False
                if not self.playing:
                    self.refresh_fx()

        def set_preview(self, png, err, full, full_err, g, raw, color):
            if g != self.gen['fx'] or self.playing:
                return
            if self.vars['auto_key'].get() and not raw:
                self.vars['key_color'].set(color)
                self.update_swatch()
            self.set_fx(png, err, g)
            self.cv.itemconfig(self.it_fx, state='normal' if raw else 'hidden')
            self.pick_ready = raw and bool(png)
            if full:
                self.img_base = tk.PhotoImage(data=base64.b64encode(full))
                self.cv.itemconfig(self.it_base, image=self.img_base)
            self.cv.itemconfig(self.it_msg, text=full_err or (err if not png and self.fx_files else ''))

        def set_fx(self, png, err, g):
            if g != self.gen['fx']:
                return
            if png:
                self.img_fx = tk.PhotoImage(data=base64.b64encode(png))
                self.cv.itemconfig(self.it_fx, image=self.img_fx)
            else:
                self.img_fx = None
                self.cv.itemconfig(self.it_fx, image='')
            self.place_fx()
            self.update_box()

        def place_fx(self):
            if not self.img_fx:
                return
            cx = self.vars['fx_cx'].get() / 100.0 * self.PW
            cy = self.vars['fx_cy'].get() / 100.0 * self.PH
            self.cv.coords(self.it_fx, cx, cy)

        def update_box(self):
            """Khung viền của layer đang được chuột điều khiển."""
            layer = self.active.get()
            self.cv.itemconfig(self.it_box, outline=LAYER_COLORS[layer])
            if layer in ('fx', 'fx2'):
                p = self.get_params()
                if layer == 'fx2':
                    if not second_effect(p):
                        self.cv.coords(self.it_box, 0, 0, 0, 0)
                        return
                    p = second_params(p)
                cached = (self.layer_cache or {}).get(layer)
                if cached is not None:
                    w = fx_width(p, self.PW)
                    h = w*cached.height/cached.width
                elif layer == 'fx' and self.img_fx:
                    w, h = self.img_fx.width(), self.img_fx.height()
                else:
                    self.cv.coords(self.it_box, 0, 0, 0, 0)
                    return
                cx, cy = p['fx_cx']/100*self.PW, p['fx_cy']/100*self.PH
                self.cv.coords(self.it_box, cx-w/2, cy-h/2, cx+w/2, cy+h/2)
                return
            box = layer_box(self.get_params(), layer, self.PW, self.PH, self.dims.get(layer))
            if box:
                self.cv.coords(self.it_box, *box)
            else:
                self.cv.coords(self.it_box, 0, 0, 0, 0)

        # ---- kéo / zoom theo layer đang chọn
        def on_press(self, e):
            self.pause_preview()
            if self.pick_mode:
                return self.do_pick(e)
            p = self.get_params()
            self.drag = dict(x=e.x, y=e.y, p=p, layer=self.active.get())

        def on_drag(self, e):
            d = self.drag
            if not d:
                return
            layer, p0 = d['layer'], d['p']
            dx, dy = e.x - d['x'], e.y - d['y']
            V = self.vars
            if layer in ('fx', 'fx2'):
                V[layer+'_cx'].set(clamp(round(p0[layer+'_cx'] + dx / self.PW * 100, 2), -50, 150))
                V[layer+'_cy'].set(clamp(round(p0[layer+'_cy'] + dy / self.PH * 100, 2), -50, 150))
                if layer == 'fx':
                    self.place_fx()
                self.update_box()
            elif layer == 'src':
                V['src_cx'].set(clamp(round(p0['src_cx'] + dx / self.PW * 100, 2), -50, 150))
                V['src_cy'].set(clamp(round(p0['src_cy'] + dy / self.PH * 100, 2), -50, 150))
                self.update_box()

            else:  # nền: kéo ảnh sang phải => cửa sổ cắt lùi sang trái
                dim = self.dims.get('bg')
                if not dim or not dim[0]:
                    return
                sw, sh = bg_size(p0, self.PW, self.PH, dim)
                ox, oy = p0['bg_ox'], p0['bg_oy']
                if sw - self.PW > 1:
                    ox = clamp(round(p0['bg_ox'] - dx / (sw - self.PW) * 100, 2), 0, 100)
                if sh - self.PH > 1:
                    oy = clamp(round(p0['bg_oy'] - dy / (sh - self.PH) * 100, 2), 0, 100)
                V['bg_ox'].set(ox)
                V['bg_oy'].set(oy)
                self.update_box()


            self.layer_changed()

        def on_release(self, e):
            was = self.drag
            self.drag = None
            if was:
                timer = self.timers.pop('layer_commit', None)
                if timer:
                    self.after_cancel(timer)
                self.draw_live_layers()
                self.refresh_base()

        def wheel_step(self, d):
            layer = self.active.get()
            key = {'bg': 'bg_scale', 'src': 'src_scale', 'fx': 'fx_scale', 'fx2': 'fx2_scale'}[layer]
            lo = 100 if layer == 'bg' else 10
            self.vars[key].set(clamp(self.vars[key].get() + d, lo, 300))
            self.on_change('layer')

        def reset_layer(self):
            layer = self.active.get()
            for k, val in LAYER_DEFAULTS[layer].items():
                self.vars[k].set(val)
            if layer == 'fx':
                self.refresh_fx()
            else:
                self.update_box()
                self.refresh_base()

        # ---- hút màu
        def update_swatch(self):
            col = self.vars['key_color'].get()
            self.sw.config(bg=col)
            self.lbl_col.config(text=col.upper())

        def choose_color(self):
            c = colorchooser.askcolor(color=self.vars['key_color'].get(), title="Chọn màu key")
            if c and c[1]:
                self.vars['auto_key'].set(False)
                self.vars['key_color'].set(c[1].upper())
                self.update_swatch()
                self.refresh_fx()

        def toggle_pick(self):
            self.pick_mode = not self.pick_mode
            self.cv.config(cursor='crosshair' if self.pick_mode else '')
            self.btn_pick.config(text="❌ Huỷ hút màu" if self.pick_mode
                                 else "🎯 Hút màu (click vào hiệu ứng)")
            self.refresh_fx()

        def do_pick(self, e):
            if not self.pick_ready or not self.img_fx:
                return
            iw, ih = self.img_fx.width(), self.img_fx.height()
            cx, cy = self.cv.coords(self.it_fx)
            x, y = int(e.x - (cx - iw / 2)), int(e.y - (cy - ih / 2))
            if not (0 <= x < iw and 0 <= y < ih):
                return
            samples = []
            for dx in range(-2, 3):
                for dy in range(-2, 3):
                    xx, yy = x + dx, y + dy
                    if 0 <= xx < iw and 0 <= yy < ih:
                        px = self.img_fx.get(xx, yy)
                        if isinstance(px, str):
                            px = [int(t) for t in px.split()]
                        samples.append(px[:3])
            self.vars['auto_key'].set(False)
            self.vars['key_color'].set('#%02X%02X%02X' % tuple(int(statistics.median(px[c] for px in samples)) for c in range(3)))
            self.update_swatch()
            self.pick_mode = False
            self.cv.config(cursor='')
            self.btn_pick.config(text="🎯 Hút màu (click vào hiệu ứng)")
            self.refresh_fx()

        def color_preset(self):
            for key, value in dict(key_mode='Giữ màu hiệu ứng', auto_key=True, key_color='#00FF00',
                                   tolerance=8, softness=0, choke=0, feather=0, spill=True).items():
                self.vars[key].set(value)
            self.update_swatch()
            self.refresh_fx()

        def preview_duration(self):
            src = self.cur(self.cb_src, self.src_files)
            if src:
                info = probe(src)
                if info['dur'] > 0:
                    return source_range(self.vars['trim_mode'].get(), info,
                                        self.vars['trim_start'].get(), self.vars['trim_end'].get())[1]
            path = src or self.cur(self.cb_fx, self.fx_files) or self.pv_bg
            return max(0.1, probe(path)['dur']) if path else 10.0

        def update_time_label(self, t):
            def stamp(v):
                millis = round(v * 1000)
                seconds, fraction = divmod(millis, 1000)
                result = f"{seconds//60:02d}:{seconds%60:02d}"
                if fraction and self.vars['trim_mode'].get() == TRIM_CUSTOM:
                    result += f".{fraction:03d}".rstrip('0')
                return result
            self.lbl_time.config(text=f"{stamp(t)} / {stamp(self.preview_duration())}")

        def seek_preview(self, value):
            # Scale.set during playback must not restart the decoder.
            if self.playing and abs(float(value) - self.play_slider) < 1.1:
                return
            self.pause_preview()
            self.preview_position = None
            self.debounce('time', self.refresh_all, 220)

        def pause_preview(self):
            self.playing = False
            self.play_id += 1
            if hasattr(self, 'btn_play'):
                self.btn_play.config(text='Phát')
            proc, self.play_proc = self.play_proc, None
            if proc is not None and proc.poll() is None:
                try:
                    proc.terminate()
                except OSError:
                    pass

        def toggle_play(self):
            if self.playing:
                self.pause_preview()
                return
            if not FFMPEG or self.preview_duration() <= 0:
                return
            self.pick_mode = False
            self.pick_ready = False
            self.cv.config(cursor='')
            self.btn_pick.config(text='🎯 Hút màu (click vào hiệu ứng)')
            for name in list(self.timers):
                self.after_cancel(self.timers.pop(name))
            self.gen['fx'] += 1
            self.gen['base'] += 1
            p = self.get_params()
            bg, src, fx = self.pv_bg, self.cur(self.cb_src, self.src_files), self.cur(self.cb_fx, self.fx_files)
            p = effect_params(p, fx)
            p['_playback'] = True
            duration = self.preview_duration()
            start = self.cur_time()
            if start >= duration - 0.15:
                start = 0.0
            self.playing = True
            self.play_id += 1
            token = self.play_id
            self.play_slider = round(start / duration * 1000)
            self.btn_play.config(text='Tạm dừng')
            self.cv.itemconfig(self.it_fx, state='hidden')
            frames = queue.Queue(maxsize=3)
            self.play_frames = frames
            width, height, fps = self.PW, self.PH, 25
            cmd = _pv_base()
            inputs = (bg, src) + ((fx,) if fx else ()) + ((second_effect(p),) if second_effect(p) else ())
            for index, path in enumerate(inputs):
                if index == 1 and path and p['trim_mode'] != TRIM_OFF:
                    cmd += _seek_source(p, path, start)
                elif path:
                    d = probe(path)['dur']
                    cmd += ['-stream_loop', '-1', '-ss', f'{start % max(d, 0.1):.4f}', '-i', path]
                else:
                    cmd += ['-f', 'lavfi', '-i', 'color=c=0x202020:s=640x360:r=25']
            cmd += ['-filter_complex', build_filter(p, width, height, str(fps), bool(fx)),
                    '-map', '[v]', '-an', '-t', str(duration-start), '-r', str(fps),
                    '-pix_fmt', 'rgb24', '-f', 'rawvideo', 'pipe:1']

            def decode():
                proc = None
                try:
                    with tempfile.TemporaryFile() as errors:
                        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=errors, creationflags=NOWIN)
                        if token != self.play_id:
                            proc.terminate()
                            return
                        self.play_proc = proc
                        n = 0
                        while token == self.play_id:
                            data = proc.stdout.read(width * height * 3)
                            if len(data) != width * height * 3:
                                break
                            while token == self.play_id:
                                try:
                                    frames.put((n, data), timeout=0.1)
                                    break
                                except queue.Full:
                                    pass
                            n += 1
                        if token == self.play_id:
                            rc = proc.wait()
                            errors.seek(0)
                            err = errors.read().decode('utf-8', 'replace')[-600:] if rc else ''
                            while token == self.play_id:
                                try:
                                    frames.put((None, err), timeout=0.1)
                                    break
                                except queue.Full:
                                    pass
                except Exception as exc:
                    self.post(lambda msg=str(exc): self.play_error(token, msg))
                finally:
                    if proc:
                        if proc.poll() is None:
                            proc.terminate()
                        proc.wait()
                        proc.stdout.close()

            threading.Thread(target=decode, daemon=True).start()
            self.after(10, lambda: self.play_tick(token, start, duration, fps, width, height))

        def play_error(self, token, message):
            if token == self.play_id:
                self.pause_preview()
                self.cv.itemconfig(self.it_msg, text=message)

        def play_tick(self, token, start, duration, fps, width, height):
            if token != self.play_id or not self.playing:
                return
            before = time.monotonic()
            try:
                n, data = self.play_frames.get_nowait()
            except queue.Empty:
                self.after(10, lambda: self.play_tick(token, start, duration, fps, width, height))
                return
            if n is None:
                self.play_error(token, data)
                return
            ppm = f'P6\n{width} {height}\n255\n'.encode() + data
            self.img_base = tk.PhotoImage(data=ppm, format='PPM')
            self.cv.itemconfig(self.it_base, image=self.img_base)
            self.cv.itemconfig(self.it_msg, text='')
            t = min(duration, start + n / fps)
            self.preview_position = t
            self.play_slider = round(t / duration * 1000)
            self.t_var.set(self.play_slider)
            self.update_time_label(t)
            delay = max(1, int(1000 / fps - (time.monotonic() - before) * 1000))
            self.after(delay, lambda: self.play_tick(token, start, duration, fps, width, height))

        # ---- xem thử đúng như render
        def exact_frame(self):
            if self.preview_duration() <= 0:
                return
            p = self.get_params()
            bg, src, fx = self.pv_bg, self.cur(self.cb_src, self.src_files), self.cur(self.cb_fx, self.fx_files)
            t, PW, PH = self.cur_time(), self.PW, self.PH
            self.lbl_status.config(text="Đang dựng khung thử...")

            def work():
                gpu_info = self.gpu_processing_info
                if not gpu_processing_reason(p,gpu_info.get('available',False),(bg,src,fx)):
                    try:
                        png, err = grab_gpu_full(p,bg,src,fx,t,PW,PH,gpu_info)
                    except Exception as exc:
                        png, err = None, str(exc)
                else:
                    png, err = grab_full(p, bg, src, fx, t, PW, PH)
                self.post(lambda: self.show_exact(png, err))
            threading.Thread(target=work, daemon=True).start()

        def show_exact(self, png, err):
            self.lbl_status.config(text="Sẵn sàng")
            if not png:
                messagebox.showerror("Lỗi", "Không dựng được khung thử:\n" + err)
                return
            w = tk.Toplevel(self)
            w.title("Khung thử — đúng filter dùng khi render")
            img = tk.PhotoImage(data=base64.b64encode(png))
            lb = tk.Label(w, image=img)
            lb.image = img
            lb.pack()

        # ---------------- GPU -----------------
        def detect_thread(self):
            try:
                res = detect_encoders()
                errors = dict(ENCODER_ERRORS)
                preferred = next((key for key in ('nvenc','amf','qsv') if res.get(key)), 'nvenc')
                gpu_info = detect_gpu_processing(preferred)
            except Exception as exc:
                res, errors = {}, {'ffmpeg': str(exc)}
                gpu_info = dict(available=False, binary=None, error=str(exc))
            names = {'nvenc': 'NVIDIA NVENC', 'qsv': 'Intel QSV', 'amf': 'AMD AMF'}
            ok = [names[k] for k, v in res.items() if v]
            txt = ('GPU encode dùng được: ' + ', '.join(ok)) if ok else 'Chưa dùng được GPU encode; xem nguyên nhân trong nhật ký'
            txt += ' | Lọc/ghép: ' + ('GPU' if gpu_info['available'] else 'CPU')
            def finish():
                self.enc_ok = res
                self.gpu_processing_info = gpu_info
                self.gpu_processing_failed = False
                self.enc_detecting = False
                self.lbl_gpu.config(text=txt)
                self.sync_render_buttons()
            self.post(finish)
            self.log('FFmpeg đang dùng: ' + str(FFMPEG))
            self.log(txt)
            if gpu_info['available']:
                self.log('FFmpeg xử lý layer bằng GPU: ' + gpu_info['binary'])
                self.log('GPU xử lý layer: ' + gpu_info.get('name', 'OpenCL'))
            elif gpu_info['error']:
                self.log('[Kiểm tra bộ lọc GPU] ' + gpu_info['error'])
            for key, error in errors.items():
                self.log('[Kiểm tra ' + names.get(key, key) + '] ' + error.strip())

        def redetect_gpu(self):
            if self.enc_detecting or self.rendering:
                return
            self.enc_detecting = True
            self.sync_render_buttons()
            self.lbl_gpu.config(text='Đang kiểm tra GPU encode')
            threading.Thread(target=self.detect_thread, daemon=True).start()

        def resolve_encoder(self, label):
            key = ENC_LABELS.get(label, 'auto')
            if key == 'auto':
                for k in ('nvenc', 'qsv', 'amf'):
                    if self.enc_ok.get(k):
                        return k
                return 'cpu'
            if key != 'cpu' and not self.enc_ok.get(key):
                for available in ('nvenc', 'qsv', 'amf'):
                    if self.enc_ok.get(available):
                        self.log(f"[!] {label} không khả dụng; dùng GPU {available} trên máy này")
                        return available
                self.log(f"[!] {label} không khả dụng trên máy này → dùng CPU")
                return 'cpu'
            return key

        # ---------------- render hàng đợi -----------------
        def tick_render_time(self):
            if self.render_time_after is not None:
                self.after_cancel(self.render_time_after)
                self.render_time_after = None
            timing = self.render_timing
            if timing is None:
                return
            snapshot = timing.snapshot()
            elapsed = render_duration(snapshot['elapsed'])
            if snapshot['ended'] is not None:
                state = 'Dừng lúc' if snapshot['stopped'] else ('Kết thúc có lỗi lúc' if snapshot['failed'] else 'Hoàn tất lúc')
                text = f"Tổng thời gian: {elapsed}   |   {state}: {render_clock_text(snapshot['ended'])}"
            elif not snapshot['ready']:
                text = f"Đã chạy: {elapsed}   |   Đang đọc thời lượng hàng đợi để ước tính"
            elif snapshot['finalizing']:
                text = f"Đã chạy: {elapsed}   |   Đang hoàn tất file kết quả"
            elif snapshot['eta'] is not None:
                eta = snapshot['eta']
                finish = datetime.now(timezone.utc) + timedelta(seconds=eta)
                text = (f"Đã chạy: {elapsed}   |   Còn khoảng: {render_duration(math.ceil(eta))}"
                        f"   |   Dự kiến xong: {render_clock_text(finish)}")
            else:
                text = f"Đã chạy: {elapsed}   |   Còn lại / dự kiến xong: đang cập nhật theo tiến độ"
            self.lbl_render_time.config(text=text)
            self.pbar.config(value=snapshot['percent'])
            if snapshot['ended'] is None:
                self.render_time_after = self.after(500, self.tick_render_time)

        def start_render(self, *, selected_only=False):
            if self.update_busy:
                self.lbl_status.config(text='Đang chuẩn bị cài cập nhật')
                return
            if self.rendering or not self.finish_trim_edit():
                return
            if self.enc_detecting:
                self.lbl_status.config(text="Đang kiểm tra GPU, chờ hoàn tất")
                return
            if not FFMPEG:
                messagebox.showerror("Thiếu ffmpeg", "Không tìm thấy ffmpeg. Để ffmpeg.exe + ffprobe.exe cạnh file tool.")
                return
            if not self.queue:
                messagebox.showwarning("Hàng đợi trống", "Thêm ít nhất 1 thư mục video nguồn ở tab ① Hàng đợi.")
                return
            # Freeze the run in queue order before any dialogs. Keep the saved queue intact.
            folders = ([self.queue[i] for i in sorted(self.selected_indices())]
                       if selected_only else list(self.queue))
            if not folders:
                self.lbl_status.config(text='Chọn ít nhất một thư mục để render')
                return
            self.capture_folder_settings(persist=True)
            p = self.get_params()
            profiles = {folder_identity(f): dict(self.folder_settings.get(folder_identity(f), {}))
                        for f in folders}
            destinations = {}
            empty_effects = []
            # A selected output must never be written into any queued input folder.
            sources = {folder_identity(folder) for folder in self.queue}
            for folder in folders:
                profile = dict(p, **profiles[folder_identity(folder)])
                if not list_videos(profile['bg_dir']):
                    messagebox.showwarning('Thiếu nền', 'Chọn thư mục video nền cho nguồn: ' + folder)
                    return
                if profile.get('fx2_enabled') and not os.path.isfile(profile.get('fx2_path', '')):
                    messagebox.showerror('Thiếu hiệu ứng 2', 'Chọn video hiệu ứng 2 hợp lệ cho nguồn: ' + folder)
                    return
                effects = list_videos(profile['fx_dir'])
                if effects and not profile['fx_random'] and profile['fx_selected'] not in [os.path.basename(f) for f in effects]:
                    messagebox.showerror('Thiếu hiệu ứng 1', 'Chọn lại hiệu ứng 1 cho nguồn: ' + folder)
                    return
                if not effects and not second_effect(profile):
                    empty_effects.append(folder)
                destination = folder_identity(output_directory(profile, folder))
                if destination in sources:
                    messagebox.showerror('Nơi lưu không hợp lệ', 'Nơi lưu không được trùng thư mục video nguồn: ' + destination)
                    return
                if destination in destinations:
                    messagebox.showerror('Trùng nơi lưu', 'Chọn nơi lưu riêng cho hai nguồn:\n' + destinations[destination] + '\n' + folder)
                    return
                destinations[destination] = folder
            if empty_effects and not messagebox.askyesno('Không có hiệu ứng',
                    'Các nguồn sau chưa có hiệu ứng. Vẫn render?\n' + '\n'.join(empty_effects)):
                return
            self.cfg.update(p)
            self.cfg['queue'] = list(self.queue)
            save_config(self.cfg)
            fx_sel = self.cur(self.cb_fx, self.fx_files)
            enc = self.resolve_encoder(p['encoder'])
            speed = SPEED_LABELS.get(p['speed'], 'fast')
            p['_render_plan'] = render_plan(p, enc)
            p['_folder_profiles'] = profiles
            p['_selected_only'] = selected_only
            workers = p['_render_plan']['workers']
            for f in folders:
                self.set_qstatus(f, 'Chờ')
            scope = 'thư mục đã chọn' if selected_only else 'thư mục trong hàng đợi'
            self.log(f"== Bắt đầu: {len(folders)} {scope} • encoder={enc} • song song={workers}")
            plan = p['_render_plan']
            self.log(f"Tài nguyên: {plan['cpus']} luồng CPU, RAM trống {plan['available_gb']} GB; "
                     f"{workers} video, {plan['filter_threads']} luồng lọc/video")
            self.pause_preview()
            for timer in self.timers.values():
                self.after_cancel(timer)
            self.timers.clear()
            self.gen['fx'] += 1
            self.stop_ev.clear()
            self.gpu_processing_failed = False
            self.set_rendering(True)
            self.render_timing = RenderTiming()
            self.tick_render_time()
            self.pbar['value'] = 0
            threading.Thread(target=self.render_worker,
                             args=(p, folders, list(self.bg_files), list(self.fx_files), fx_sel,
                                   enc, speed, workers, bool(p['hwdec'])), daemon=True).start()

        def render_worker(self, p, folders, bgs, fxs, fx_sel, enc, speed, workers, hw):
            try:
                self._render_worker(p, folders, bgs, fxs, fx_sel, enc, speed, workers, hw)
            except Exception as exc:
                self.render_timing.finish(self.stop_ev.is_set(), error=True)
                text = 'Lỗi hàng đợi: ' + str(exc)
                self.log(text)
                def failed():
                    self.set_rendering(False)
                    self.lbl_status.config(text=text)
                    self.tick_render_time()
                self.post(failed)

        def _render_worker(self, p, folders, bgs, fxs, fx_sel, enc, speed, workers, hw):
            t0 = time.monotonic()
            timing = self.render_timing
            plans = [(f, list_videos(f)) for f in folders]
            total = sum(len(v) for _, v in plans)
            names = [folder_label(f) for f in folders]
            st = dict(done=0, fails=0, folder=0, short=0)
            lock = threading.Lock()
            last_ui = [0.0]
            last_bg = [None]

            # Scan every source before estimating, excluding existing outputs even
            # in folders that have not started yet. A 1-minute video has less weight
            # than a 1-hour video, and parallel progress is added in media seconds.
            for fi, (folder, vids) in enumerate(plans):
                folder_p = folder_params(p, folder)
                out_dir = output_directory(folder_p, folder)
                for vi, source in enumerate(vids):
                    if self.stop_ev.is_set():
                        break
                    target = os.path.join(out_dir, output_stem(folder_p, source) + '.mp4')
                    skipped = p['skip_done'] and os.path.exists(target)
                    duration = 1
                    if not skipped:
                        info = probe(source)
                        _, duration = clip_range(folder_p, info)
                        skipped = info['dur'] > 0 and duration <= 0
                    timing.register((fi, vi), duration or 1, skipped)
            timing.prepared()

            def ui(force=False):
                now = time.monotonic()
                if not force and now - last_ui[0] < 0.25:
                    return
                last_ui[0] = now
                pct = timing.snapshot()['percent']
                txt = f"Thư mục {st['folder']}/{len(folders)} • {st['done']}/{total} video • {pct:.0f}%"
                self.post(lambda: self.lbl_status.config(text=txt))

            for fi, (folder, vids) in enumerate(plans):
                if self.stop_ev.is_set():
                    self.set_qstatus(folder, 'Đã dừng')
                    continue
                st['folder'] = fi + 1
                folder_p = folder_params(p, folder)
                folder_p['_render_plan'] = render_plan(folder_p, enc)
                folder_workers = folder_p['_render_plan']['workers']
                folder_bgs = list_videos(folder_p['bg_dir'])
                folder_fxs = list_videos(folder_p['fx_dir'])
                folder_fx_sel = next((path for path in folder_fxs
                                      if os.path.basename(path) == folder_p['fx_selected']), None)
                if not vids:
                    self.set_qstatus(folder, 'Trống (không có video)')
                    self.log(f"— {names[fi]}: không có video, bỏ qua")
                    continue
                out_dir = output_directory(folder_p, folder)
                try:
                    if not folder_bgs:
                        raise RuntimeError('Không còn video nền cho nguồn này')
                    if folder_p['fx_selected'] and not folder_p['fx_random'] and folder_fx_sel is None:
                        raise RuntimeError('Không tìm thấy hiệu ứng đã chọn: ' + folder_p['fx_selected'])
                    if second_effect(folder_p) and not os.path.isfile(second_effect(folder_p)):
                        raise RuntimeError('Không tìm thấy hiệu ứng 2: ' + second_effect(folder_p))
                    os.makedirs(out_dir, exist_ok=True)
                except Exception as e:
                    self.log(f"✘ {names[fi]}: không chuẩn bị được nguồn/nơi xuất ({e})")
                    self.set_qstatus(folder, 'Lỗi thư mục xuất')
                    for vi in range(len(vids)):
                        timing.settle((fi, vi), False)
                        st['done'] += 1
                        st['fails'] += 1
                    ui(True)
                    continue

                jobs = []
                n_done_f = [0]
                n_fail_f = [0]
                short_count = 0
                for vi, s in enumerate(vids):
                    stem = output_stem(folder_p, s)
                    target = os.path.join(out_dir, stem + '.mp4')
                    if p['skip_done'] and os.path.exists(target):
                        timing.skip((fi, vi))
                        st['done'] += 1
                        n_done_f[0] += 1
                        continue
                    info = probe(s)
                    _, duration = clip_range(folder_p, info)
                    if info['dur'] > 0 and duration <= 0:
                        timing.skip((fi, vi))
                        st['done'] += 1
                        st['short'] += 1
                        short_count += 1
                        n_done_f[0] += 1
                        self.log(f"— {os.path.basename(s)}: {short_source_message(folder_p)}")
                        continue
                    pool = [b for b in folder_bgs if b != last_bg[0]] or folder_bgs
                    bg = random.choice(pool)
                    last_bg[0] = bg
                    if not folder_fxs:
                        fx = None
                    elif folder_p['fx_random']:
                        fx = random.choice(folder_fxs)
                    else:
                        fx = folder_fx_sel
                    timing.activate((fi, vi), duration or 1)
                    out = target if p['skip_done'] else unique_out(out_dir, stem)
                    jobs.append((vi, dict(src=s, bg=bg, fx=fx, out=out)))
                skipped = n_done_f[0]
                if skipped > short_count:
                    self.log(f"— {names[fi]}: bỏ qua {skipped - short_count} video đã có kết quả")
                self.log(f"▼ Thư mục {fi + 1}/{len(folders)}: {names[fi]}  ({len(jobs)} video cần render) → {out_dir}")
                self.set_qstatus(folder, f"Đang chạy {skipped}/{len(vids)}")
                self.log(f"Layer riêng: {names[fi]} | {folder_p['canvas']} | {trim_label(folder_p)} | "
                         f"{folder_workers} video song song | hiệu ứng: "
                         + ('ngẫu nhiên' if folder_p['fx_random'] else folder_p['fx_selected']))

                def work(item, fi=fi, folder=folder, nv=len(vids), folder_p=folder_p):
                    vi, j = item
                    if self.stop_ev.is_set():
                        return
                    name = os.path.basename(j['src'])
                    self.log(f"Nguồn: {folder} | Lưu: {j['out']} | Hiệu ứng 2: {second_effect(folder_p) or '(tắt)'}")
                    self.log(f"▶ {name} | nền: {os.path.basename(j['bg'])} | fx: "
                             f"{os.path.basename(j['fx']) if j['fx'] else '-'}")
                    ts = time.monotonic()

                    def on_prog(frac):
                        timing.update((fi, vi), frac)
                        ui()
                    try:
                        ok, err = self.run_job(folder_p, j, enc, speed, hw, on_prog)
                    except Exception as exc:
                        ok, err = False, str(exc)
                    if self.stop_ev.is_set():
                        return
                    timing.settle((fi, vi), ok)
                    with lock:
                        st['done'] += 1
                        n_done_f[0] += 1
                        if not ok:
                            n_fail_f[0] += 1
                            st['fails'] += 1
                    if ok:
                        self.log(f"✔ {name} ({time.monotonic() - ts:.1f}s)")
                    elif not self.stop_ev.is_set():
                        self.log(f"✘ {name} lỗi:\n{err}")
                    self.set_qstatus(folder, f"Đang chạy {n_done_f[0]}/{nv}")
                    ui(True)

                def live_limit():
                    current = dict(folder_p, workers=getattr(self, 'worker_limit', folder_p['workers']))
                    return render_plan(current, enc)['workers']

                def active_changed(count):
                    cap = live_limit()
                    text = f'Đang xử lý: {count} video / giới hạn {cap}'
                    if count > cap:
                        text += ' — chờ video dư hoàn tất'
                    if hasattr(self, 'lbl_concurrency'):
                        def show(value=text, active=count):
                            self.active_jobs = active
                            self.lbl_concurrency.config(text=value)
                        self.post(show)

                run_limited_jobs(jobs, work, live_limit, self.stop_ev, active_changed)

                if self.stop_ev.is_set():
                    self.set_qstatus(folder, f"Đã dừng ({n_done_f[0]}/{len(vids)})")
                elif n_fail_f[0]:
                    self.set_qstatus(folder, f"Lỗi {n_fail_f[0]} video ({n_done_f[0] - n_fail_f[0]}/{len(vids)} xong)")
                else:
                    status = (f"Xong {len(vids)-short_count}, bỏ qua {short_count}" if short_count
                              else f"Xong {len(vids)}/{len(vids)}")
                    self.set_qstatus(folder, status)
                    self.log(f"✔ Xong thư mục {names[fi]}" + (" → chuyển sang thư mục kế tiếp" if fi + 1 < len(plans) else ""))

            scope = f"{len(folders)} thư mục đã chọn" if p.get('_selected_only') else 'hàng đợi'
            msg = ("Đã dừng" if self.stop_ev.is_set() else
                   f"Xong {scope}: {total - st['fails'] - st['short']}/{total} video trong {time.monotonic() - t0:.0f}s")
            if st['short']:
                msg += f" • Bỏ qua {st['short']} video quá ngắn"
            self.log("== " + msg)
            timing.finish(self.stop_ev.is_set())

            def fin():
                self.set_rendering(False)
                self.lbl_status.config(text=msg)
                self.tick_render_time()
                if not self.stop_ev.is_set():
                    try:
                        import winsound
                        winsound.MessageBeep()
                    except Exception:
                        pass
            self.post(fin)

        def prepare_background(self, p, path, enc):
            target, size = background_proxy_target(p, path)
            if target is None:
                return path
            with _background_guard:
                lock = _background_locks.setdefault(target, threading.Lock())
            while not lock.acquire(timeout=.2):
                if self.stop_ev.is_set():
                    raise RuntimeError('stopped')
            temporary = None
            try:
                if os.path.isfile(target) and os.path.getsize(target) > 100:
                    return target
                if self.stop_ev.is_set():
                    raise RuntimeError('stopped')
                os.makedirs(BACKGROUND_CACHE, exist_ok=True)
                temporary = target + f'.{os.getpid()}.{threading.get_ident()}.part.mp4'
                self.log(f'Nền 360p: tạo bản {size[0]}x{size[1]} một lần: {os.path.basename(path)}')
                info = probe(path)
                threads = max(1, min(8, (os.cpu_count() or 4)//4))
                binary = getattr(self, 'gpu_processing_info', {}).get('encode_binary') or FFMPEG
                for codec in ([enc, 'cpu'] if enc == 'nvenc' else ['cpu']):
                    cmd = [binary, '-y', '-hide_banner', '-loglevel', 'error', '-nostdin', '-nostats',
                           '-progress', 'pipe:1', '-threads', str(threads), '-i', path,
                           '-map', '0:v:0', '-an', '-sn', '-dn',
                           '-vf', f'scale={size[0]}:{size[1]}:flags=bilinear,setsar=1',
                           '-fps_mode', 'passthrough']
                    if codec == 'nvenc':
                        cmd += ['-c:v', 'h264_nvenc', '-preset', 'p1', '-rc', 'vbr', '-cq', '20', '-b:v', '0']
                    else:
                        cmd += ['-c:v', 'libx264', '-preset', 'ultrafast', '-crf', '18']
                    cmd += ['-pix_fmt', 'yuv420p', '-threads', str(threads), '-f', 'mp4', temporary]
                    rc, err = self.run_proc(cmd, info['dur'], lambda _: None)
                    if self.stop_ev.is_set():
                        raise RuntimeError('stopped')
                    if rc == 0 and os.path.isfile(temporary):
                        os.replace(temporary, target)
                        self.log('Nền 360p đã sẵn sàng; các video sau dùng lại bản này.')
                        return target
                self.log('Không tạo được bản nền nhỏ; dùng nền gốc và thu nhỏ trực tiếp: ' + err[-300:])
                return path
            finally:
                if temporary:
                    self.cleanup(temporary)
                lock.release()

        def prepare_effect(self, p, fx, fps):
            target, graph = effect_cache_plan(p, fx, fps)
            with _effect_cache_guard:
                lock = _effect_cache_locks.setdefault(target, threading.Lock())
            while not lock.acquire(timeout=.2):
                if self.stop_ev.is_set():
                    raise RuntimeError('stopped')
            temporary = None
            try:
                if os.path.isfile(target) and os.path.getsize(target) > 100:
                    return target
                if self.stop_ev.is_set():
                    raise RuntimeError('stopped')
                os.makedirs(EFFECT_CACHE, exist_ok=True)
                temporary = target + f'.{os.getpid()}.{threading.get_ident()}.part.mov'
                self.log('Tạo hiệu ứng trong suốt một lần: ' + os.path.basename(fx))
                cmd = [FFMPEG, '-y', '-hide_banner', '-loglevel', 'error', '-nostdin',
                       '-progress', 'pipe:1', '-filter_complex_threads', '4', '-threads', '2',
                       '-i', fx, '-filter_complex', graph, '-map', '[fx]', '-an',
                       '-c:v', 'qtrle', '-pix_fmt', 'argb', '-threads', '2', '-f', 'mov', temporary]
                rc, error = self.run_proc(cmd, max(.1, probe(fx)['dur']), lambda _: None)
                if self.stop_ev.is_set():
                    raise RuntimeError('stopped')
                if rc or not os.path.isfile(temporary) or os.path.getsize(temporary) <= 100:
                    raise RuntimeError(error or 'Không tạo được cache hiệu ứng')
                os.replace(temporary, target)
                self.log('Hiệu ứng đã sẵn sàng; dùng lại các khung RGBA không mất dữ liệu.')
                return target
            finally:
                if temporary:
                    self.cleanup(temporary)
                lock.release()

        def run_job(self, p, j, enc, speed, hw, on_prog):
            info = probe(j['src'])
            if info['dur'] <= 0:
                return False, "Không đọc được thời lượng video nguồn"
            _, duration = clip_range(p, info)
            if duration <= 0:
                return False, short_source_message(p)
            if self.stop_ev.is_set():
                return False, 'stopped'
            j = dict(j)
            j['bg'] = self.prepare_background(p, j['bg'], enc)
            p = dict(p)

            hw = choose_hwdecode(p, (j['src'], j['bg'], j['fx']), hw)
            tmp = j['out'] + '.part'  # render ra file tạm, xong mới đổi tên => bị ngắt không để lại file hỏng
            gpu_info = getattr(self, 'gpu_processing_info', {})
            gpu_reason = gpu_processing_reason(p, gpu_info.get('available', False), (j['bg'], j['src'], j['fx']))
            if not gpu_reason:
                gpu_params = dict(p, _disable_cuda=getattr(self, 'cuda_decode_failed', False))
                for gpu_attempt in range(2):
                    cmd = []
                    try:
                        if gpu_attempt:
                            gpu_params = dict(p, _gpu_io_legacy=True)
                        cmd = build_gpu_cmd(gpu_params, j['bg'], j['src'], j['fx'], tmp, enc, speed, info,
                                            gpu_info['binary'], gpu_info.get('device','opencl=ocl:,device_type=gpu'),
                                            gpu_info.get('encode_binary'))
                        if self.stop_ev.is_set():
                            return False, 'stopped'
                        decoder = 'CUDA + CPU' if '-hwaccel' in cmd else 'CPU đa luồng'
                        self.log(f'Ghép/tách nền: GPU OpenCL; giải mã {decoder}; mã hóa {enc}')
                        on_prog(0.)
                        rc, error = self.run_proc(cmd, duration, on_prog)
                        if self.stop_ev.is_set():
                            self.cleanup(tmp)
                            return False, 'stopped'
                        if rc == 0:
                            os.replace(tmp, j['out'])
                            self.log(f"Đã xuất bằng GPU OpenCL + {enc}: {os.path.basename(j['out'])}")
                            return True, ''
                    except Exception as exc:
                        error = str(exc)
                    self.cleanup(tmp)
                    if '-hwaccel' in cmd:
                        self.cuda_decode_failed = True
                    if not gpu_attempt:
                        self.log('[!] Thử lại video này bằng giải mã CPU + ghép GPU:\n' + error)
                self.log('[!] Video này cần bộ lọc CPU dự phòng; các video sau vẫn thử GPU:\n' + error)
            elif p.get('gpu_processing', True) and gpu_reason:
                self.log('Xử lý layer: CPU. ' + gpu_reason)
            if j.get('fx') and p['fx_opacity'] > 0:
                try:
                    p['_cached_fx'] = self.prepare_effect(p, j['fx'], info['fps_str'])
                except Exception as exc:
                    if self.stop_ev.is_set():
                        return False, 'stopped'
                    self.log('Cache hiệu ứng chưa dùng được; xử lý trực tiếp: ' + str(exc))
            self.log(f"Xuất {enc}; giải mã {'GPU' if hw else 'CPU'}: {os.path.basename(j['src'])}")
            attempts = [(enc, hw)]
            if enc != 'cpu' and hw:
                attempts.append((enc, False))
            if enc != 'cpu' or hw:
                attempts.append(('cpu', False))
            tail = ''
            for k, (e, h) in enumerate(attempts):
                if self.stop_ev.is_set():
                    return False, 'stopped'
                cmd = build_cmd(p, j['bg'], j['src'], j['fx'], tmp, e, speed, info, h)
                if self.stop_ev.is_set():
                    return False, 'stopped'
                on_prog(0.)
                rc, tail = self.run_proc(cmd, duration, on_prog)
                if (rc and not self.stop_ev.is_set() and not p.get('_key_exact')
                        and any(marker in tail.lower() for marker in ('lut3d', 'unpremultiply'))):
                    self.log('[!] FFmpeg không chạy được bộ hút màu tăng tốc; thử bộ hút màu chính xác')
                    p = dict(p, _key_exact=True)
                    self.cleanup(tmp)
                    cmd = build_cmd(p, j['bg'], j['src'], j['fx'], tmp, e, speed, info, h)
                    if self.stop_ev.is_set():
                        return False, 'stopped'
                    on_prog(0.)
                    rc, tail = self.run_proc(cmd, duration, on_prog)
                if self.stop_ev.is_set():
                    self.cleanup(tmp)
                    return False, 'stopped'
                if rc == 0:
                    try:
                        os.replace(tmp, j['out'])
                        self.log(f"Đã xuất bằng {e}: {os.path.basename(j['out'])}")
                        return True, ''
                    except Exception as ex:
                        return False, f"Không đổi tên được file kết quả: {ex}"
                self.cleanup(tmp)
                if k + 1 < len(attempts):
                    next_encoder, next_hw = attempts[k + 1]
                    self.log(f"[!] Lỗi {e} (giải mã GPU={h}):\n{tail}\nThử lại: {next_encoder}, giải mã GPU={next_hw}")
            return False, tail

        def cleanup(self, path):
            try:
                if os.path.exists(path):
                    os.remove(path)
            except Exception:
                pass

        def run_pipeline(self, pipeline, dur, on_prog):
            if self.stop_ev.is_set():
                return -1, 'stopped'
            producer = None
            with tempfile.TemporaryFile() as error_log:
                try:
                    producer = subprocess.Popen(pipeline.producer, stdout=subprocess.PIPE,
                                                stderr=error_log, creationflags=NOWIN)
                    with self.proc_lock:
                        self.procs.add(producer)
                        if self.stop_ev.is_set():
                            producer.terminate()
                    rc, error = self.run_proc(pipeline.consumer, dur, on_prog, stdin=producer.stdout)
                    if rc and producer.poll() is None:
                        producer.terminate()
                    try:
                        producer.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        producer.kill()
                        producer.wait()
                    error_log.seek(0, os.SEEK_END)
                    size = error_log.tell()
                    error_log.seek(max(0, size - 4000))
                    detail = error_log.read().decode('utf-8', 'replace')
                    return rc or producer.returncode, '\n'.join(filter(None, (detail, error)))
                except Exception as exc:
                    return -1, str(exc)
                finally:
                    if producer:
                        if producer.poll() is None:
                            producer.terminate()
                            try:
                                producer.wait(timeout=5)
                            except subprocess.TimeoutExpired:
                                producer.kill()
                                producer.wait()
                        if producer.stdout:
                            producer.stdout.close()
                        with self.proc_lock:
                            self.procs.discard(producer)

        def run_proc(self, cmd, dur, on_prog, stdin=None):
            if isinstance(cmd, RenderPipeline):
                return self.run_pipeline(cmd, dur, on_prog)
            if self.stop_ev.is_set():
                return -1, 'stopped'
            try:
                pr = subprocess.Popen(cmd, stdin=stdin, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                      text=True, encoding='utf-8', errors='replace',
                                      creationflags=NOWIN)
                if stdin is not None:
                    stdin.close()
            except Exception as e:
                return -1, str(e)
            with self.proc_lock:
                self.procs.add(pr)
                if self.stop_ev.is_set():
                    try:
                        pr.terminate()
                    except OSError:
                        pass
            lines = []
            try:
                for line in pr.stdout:
                    line = line.strip()
                    if line.startswith(('out_time_us=', 'out_time_ms=')):
                        try:
                            on_prog(int(line.split('=')[1]) / 1e6 / dur)
                        except ValueError:
                            pass
                    elif line.split('=', 1)[0] not in {
                            'frame', 'fps', 'stream_0_0_q', 'bitrate', 'total_size',
                            'out_time', 'dup_frames', 'drop_frames', 'speed', 'progress'}:
                        lines.append(line)
                        if len(lines) > 100:
                            del lines[:50]
                pr.wait()
            finally:
                if pr.stdout:
                    pr.stdout.close()
                with self.proc_lock:
                    self.procs.discard(pr)
            return pr.returncode, "\n".join(lines[-8:])

        def stop_render(self):
            self.stop_ev.set()
            with self.proc_lock:
                for pr in list(self.procs):
                    try:
                        pr.terminate()
                    except Exception:
                        pass
            if self.rendering:
                self.lbl_status.config(text="Đang dừng...")

        def _save_workspace(self):
            if not self.finish_trim_edit():
                raise RuntimeError('Hãy kiểm tra lại số giây cắt.')
            self.capture_folder_settings()
            self.cfg.update(self.get_params())
            self.cfg['theme'] = self.theme
            if not self.persist_folder_settings():
                raise RuntimeError('Không lưu được cấu hình hiện tại.')
            if self.story:
                if not self.story.persist():
                    raise RuntimeError('Không lưu được dự án Làm ảnh.')
                groups = self.story.group_queue
                if groups.save_error:
                    groups._checkpoint()
                    if groups.save_error:
                        raise RuntimeError(groups.save_error)

        def activate_update(self, new_exe):
            if self.rendering or (self.story and self.story.running):
                raise RuntimeError('Hãy dừng render trước khi cập nhật.')
            self._save_workspace()
            updater.activate(APP_DIR, new_exe)
            self._shutdown()

        def on_close(self):
            if self.update_busy:
                update_ui.open_updates(self)
                return
            if self.rendering or (self.story and self.story.running):
                messagebox.showinfo('Đang xuất video', 'Bấm Dừng hoặc chờ xuất xong trước khi đóng tool.', parent=self)
                return
            try:
                self._save_workspace()
                reset_on_exit(APP_DIR, CONFIG_PATH, self.story)
            except (RuntimeError, ValueError, OSError, tk.TclError) as exc:
                if not messagebox.askyesno('Chưa đặt lại được phiên', f'{exc}\n\n'
                        'Chọn Không để kiểm tra và lưu lại. Vẫn thoát khi chưa đặt lại?',
                        default='no', parent=self):
                    return
            self._shutdown()

        def _shutdown(self):
            self._closing = True
            for token in self.timers.values():
                self.after_cancel(token)
            self.timers.clear()
            if self.folder_save_timer:
                self.after_cancel(self.folder_save_timer)
            if self.story:
                self.story._cancel_scan()
                self.story.preview.cancel()
            update_ui.stop_updates(self)
            self.pause_preview()
            self.stop_render()
            if self._poll_timer is not None:
                self.after_cancel(self._poll_timer)
            self.destroy()


def main():
    if tk is None:
        print("Python của bạn thiếu tkinter. Cài lại Python từ python.org (tick 'tcl/tk').")
        return
    if not FFMPEG or not FFPROBE:
        r = tk.Tk()
        r.withdraw()
        messagebox.showerror(
            "Thiếu ffmpeg",
            "Không tìm thấy ffmpeg.exe / ffprobe.exe.\n\n"
            "Tải bản 'release essentials' ở gyan.dev/ffmpeg/builds, giải nén, "
            "copy ffmpeg.exe và ffprobe.exe (trong thư mục bin) để cạnh file tool này.")
        return
    app = App()
    if '--start-queue' in sys.argv:
        # Explicit one-shot restart after an approved upgrade. Normal shortcuts
        # never pass this flag and remain idle when opened.
        def start_when_ready():
            if app.enc_detecting:
                app.after(250, start_when_ready)
            else:
                app.start_render()
        app.after(250, start_when_ready)
    app.mainloop()


if __name__ == '__main__':
    if '--self-test' in sys.argv:
        report = {'ok': False}
        try:
            root = tk.Tk()
            root.withdraw()
            configure_fonts(root)
            sample = ImageTk.PhotoImage(Image.new('RGB', (8,8)), master=root)
            from story_ui import StoryEditor
            from story_captions import write_ass
            import story_batch
            import story_groups
            import tempfile
            with tempfile.TemporaryDirectory() as directory:
                editor = StoryEditor(root, directory, FFMPEG, FFPROBE, encoder_args)
                track = os.path.join(directory, 'check.ass')
                write_ass(track, [dict(start=0, end=1, text='Thử phụ đề\ntrên ba dòng\nvới nội dung dài hơn khung')],
                          dict(width=25), 1280, 720)
                with open(track, encoding='utf-8-sig') as stream:
                    if stream.read().count(r'\N') != 1 or not editor.subs.get()['style']['two_lines']:
                        raise RuntimeError('Subtitle wrapping check failed.')
                if not editor.persist():
                    raise RuntimeError('Story project could not be saved.')
                editor.tabs.select(editor.group_queue)
                root.update()
                if not editor.group_queue.pane.grid_info() or editor.single_bar.grid_info():
                    raise RuntimeError('Folder queue did not open.')
                editor.tabs.select(editor.source)
                temp = Path(directory)
                config = temp / 'batch_overlay_tool_config.json'
                config.write_text(json.dumps({'queue': [directory]}), encoding='utf-8')
                editor.p['source'] = str(temp / '001.mp4')
                editor.p['subtitles']['style']['font'] = 'Arial'
                story_batch.save_session(editor.data, editor.autosave)
                group = story_groups.capture(editor.data, temp / 'output')
                story_groups.save_queue([group], editor.group_queue.path)
                reset_on_exit(temp, config, editor)
                blank = story_batch.read_session(editor.autosave)['jobs'][0]['project']
                if (json.loads(config.read_text(encoding='utf-8')) != default_config()
                        or story_groups.read_queue(editor.group_queue.path) or blank['source']
                        or blank['subtitles']['style']['font'] != 'Calibri'):
                    raise RuntimeError('Workspace reset check failed.')
                if os.name == 'nt' and getattr(sys, 'frozen', False):
                    # Exercise the packaged shell bindings only inside the temporary profile.
                    import client_shortcuts
                    import windows_links
                    programs = temp / 'Programs'
                    old = programs / 'BatchOverlayTool_v5.17' / 'BatchOverlayTool'
                    (old / '_internal').mkdir(parents=True)
                    (old / 'ffmpeg' / 'bin').mkdir(parents=True)
                    for relative in ('BatchOverlayTool.exe', 'ffmpeg/bin/ffmpeg.exe', 'ffmpeg/bin/ffprobe.exe'):
                        (old / relative).touch()
                    (old / 'HUONG_DAN.txt').write_text('BATCH OVERLAY TOOL v5.17 CHO WINDOWS 64 BIT')
                    desktop = temp / 'Desktop'
                    desktop.mkdir()
                    shortcut = desktop / 'Lối tắt thử.lnk'
                    windows_links.redirect(shortcut, None, old / client_shortcuts.EXE, None)
                    check = client_shortcuts.migrate_shortcuts(
                        sys.executable, updater.CURRENT_VERSION, programs=programs,
                        desktop=desktop, start_menu=temp / 'Start Menu')
                    if check['updated'] != 1 or windows_links.read_target(shortcut) != Path(sys.executable):
                        raise RuntimeError('Shortcut migration check failed.')
            root.update()
            root.destroy()
            for binary in (FFMPEG, FFPROBE):
                if not binary or not os.path.isfile(binary):
                    raise RuntimeError('Missing bundled binary: ' + str(binary))
                subprocess.run([binary, '-version'], capture_output=True, creationflags=NOWIN, check=True, timeout=10)
            report = {'ok': True, 'version': updater.CURRENT_VERSION, 'app_dir': APP_DIR,
                      'ffmpeg': FFMPEG, 'ffprobe': FFPROBE, 'story_editor': True,
                      'folder_profiles': True, 'story_queue': True, 'two_line_captions': True,
                      'reset_on_exit': True, 'caption_font': blank['subtitles']['style']['font'],
                      'ui_font': ui_font(10)[0],
                      'shortcut_migration': os.name == 'nt' and bool(getattr(sys, 'frozen', False)),
                      'python_bundled': bool(getattr(sys, 'frozen', False))}
        except Exception as exc:
            report['error'] = str(exc)
        with open(sys.argv[sys.argv.index('--self-test')+1], 'w', encoding='utf-8') as f:
            json.dump(report, f, ensure_ascii=False, indent=2)
        sys.exit(0 if report['ok'] else 1)
    try:
        import ctypes
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass
    main()

