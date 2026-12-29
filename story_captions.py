"""Editable text/timing imports and styled libass tracks for the story editor."""
from html import unescape
from functools import lru_cache
import math
import os
from pathlib import Path
import re
import unicodedata

from PIL import ImageFont


def default_style():
    return dict(font='Calibri', size=56, bold=False, color='#FFFF00',
                outline=2, outline_color='#000000', box_color='#000000',
                box_opacity=53, padding=30, width=50, x=51, y=85, delay=0, two_lines=True)


def _number(value, field, lo=0, hi=math.inf):
    try:
        number = float(str(value).replace(',', '.'))
    except (ValueError, TypeError, OverflowError):
        number = math.nan
    if not math.isfinite(number * 1000) or not lo <= number <= hi:
        raise ValueError(f'Giá trị {field} không hợp lệ.')
    return number


def validate_style(style):
    result = default_style()
    if not isinstance(style, dict):
        raise ValueError('Thiếu thông số phụ đề.')
    result.update({key: style[key] for key in result if key in style})
    font = result['font']
    if (not isinstance(font, str) or not font.strip() or not font.isprintable()
            or any(ch in font for ch in ',{}\\')):
        raise ValueError('Tên phông chữ không hợp lệ.')
    result['font'] = font.strip()
    for key in ('color', 'outline_color', 'box_color'):
        if not re.fullmatch(r'#[0-9a-fA-F]{6}', str(result[key])):
            raise ValueError('Màu phụ đề phải có dạng #RRGGBB.')
    if not isinstance(result['bold'], bool):
        raise ValueError('Thông số chữ đậm không hợp lệ.')
    if not isinstance(result['two_lines'], bool):
        raise ValueError('Thông số giới hạn dòng phụ đề không hợp lệ.')
    for key, label, lo, hi in (
            ('size', 'cỡ chữ', 1, 1080), ('outline', 'viền chữ', 0, 1080),
            ('box_opacity', 'độ đậm nền', 0, 100), ('padding', 'đệm nền', 0, 1080),
            ('width', 'chiều rộng phụ đề', 1, 100), ('x', 'vị trí X', 0, 100),
            ('y', 'vị trí Y', 0, 100), ('delay', 'độ trễ phụ đề', -86400, 86400)):
        result[key] = _number(result[key], label, lo, hi)
    return result


def validate_cues(cues):
    if not isinstance(cues, (list, tuple)):
        raise ValueError('Danh sách phụ đề không hợp lệ.')
    rows = []
    for i, cue in enumerate(cues, 1):
        if not isinstance(cue, dict) or not isinstance(cue.get('text'), str):
            raise ValueError(f'Sai định dạng phụ đề ở dòng {i}.')
        start = _number(cue.get('start'), f'bắt đầu ở dòng {i}')
        end = _number(cue.get('end'), f'kết thúc ở dòng {i}')
        if start >= end:
            raise ValueError(f'Dòng {i} phải kết thúc sau thời điểm bắt đầu.')
        text = '\n'.join(line.strip() for line in cue['text'].splitlines() if line.strip())
        if not text or '\x00' in text:
            raise ValueError(f'Kiểm tra nội dung phụ đề ở dòng {i}.')
        rows.append(dict(start=start, end=end, text=text))
    return sorted(rows, key=lambda row: row['start'])


_TIME = r'(?:(\d+):)?(\d{1,2}):([0-5]\d)[.,](\d{1,3})'
_SPAN = re.compile(r'^\s*(?P<start>[\d:.,]+)\s*-->\s*(?P<end>[\d:.,]+)(?:\s+.*)?$')
_ASS_TEXT = str.maketrans({'{': '｛', '}': '｝', '\\': '＼', '\n': r'\N'})


def _seconds(text):
    match = re.fullmatch(_TIME, text.strip())
    if not match:
        raise ValueError('Sai định dạng thời gian phụ đề.')
    hour, minute, second, frac = match.groups()
    if hour and int(minute) >= 60:
        raise ValueError('Số phút trong mốc phụ đề phải nhỏ hơn 60.')
    return int(hour or 0)*3600 + int(minute)*60 + int(second) + int(frac.ljust(3, '0'))/1000


def _plain(text):
    text = re.sub(r'\{\\[^{}]*\}', '', text)
    text = re.sub(r'<br\s*/?>', '\n', text, flags=re.I)
    # WebVTT formatting, voice labels and inline karaoke timestamps.
    return unescape(re.sub(r'</?[a-zA-Z][^<>]*>|<[\d:.]+>', '', text)).strip()


def _srt_vtt(text):
    for block in re.split(r'\n[ \t]*\n+', text.strip()):
        lines = block.strip().splitlines()
        if not lines or re.match(r'^(?:NOTE\b|STYLE$|REGION$)', lines[0]):
            continue
        starts = [i for i, line in enumerate(lines) if _SPAN.fullmatch(line)]
        if not starts and any('-->' in line for line in lines):
            raise ValueError('Sai định dạng mốc thời gian SRT hoặc VTT.')
        # Some SRT exporters omit blank separators between numbered cues.
        for index, stop in zip(starts, starts[1:] + [len(lines)]):
            if stop < len(lines) and stop > index + 2 and lines[stop-1].strip().isdigit():
                stop -= 1
            words = _plain('\n'.join(lines[index+1:stop]))
            if not words:
                continue
            span = _SPAN.fullmatch(lines[index])
            yield dict(start=_seconds(span['start']), end=_seconds(span['end']), text=words)


def _ass(text):
    fields = 'layer,start,end,style,name,marginl,marginr,marginv,effect,text'.split(',')
    events = False
    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith('['):
            events = line.lower() == '[events]'
        if not events:
            continue
        key, _, value = line.partition(':')
        if key.lower() == 'format':
            fields = [field.strip().lower() for field in value.split(',')]
        elif key.lower() == 'dialogue':
            row = dict(zip(fields, value.split(',', len(fields)-1)))
            if not {'start', 'end', 'text'} <= row.keys():
                raise ValueError('Thiếu thời gian hoặc nội dung dòng ASS.')
            # Drop drawing events and discard all style commands from the imported track.
            if re.search(r'\{[^{}]*\\p[1-9]', row['text']):
                continue
            words = _plain(re.sub(r'\\[Nn]', '\n', row['text'].replace(r'\h', ' ')))
            if words:
                yield dict(start=_seconds(row['start']), end=_seconds(row['end']), text=words)


def load_cues(path):
    path = Path(path)
    data = path.read_bytes()
    encoding = 'utf-16' if data.startswith((b'\xff\xfe', b'\xfe\xff')) else 'utf-8-sig'
    if encoding == 'utf-8-sig' and b'\0' in data[:64]:
        encoding = 'utf-16-be' if data.startswith(b'\0') else 'utf-16-le'
    try:
        text = data.decode(encoding).replace('\r\n', '\n').replace('\r', '\n')
    except UnicodeError as exc:
        raise ValueError('Lưu phụ đề bằng UTF-8 hoặc UTF-16 rồi mở lại.') from exc
    parser = _ass if path.suffix.lower() in ('.ass', '.ssa') else _srt_vtt
    cues = validate_cues(list(parser(text)))
    if not cues:
        raise ValueError('Không tìm thấy phụ đề có thời gian. Chọn tệp SRT, VTT hoặc ASS.')
    return cues


def _timestamp(ticks, ass=False):
    seconds, frac = divmod(ticks, 100 if ass else 1000)
    minutes, sec = divmod(seconds, 60)
    hour, minute = divmod(minutes, 60)
    if ass:
        return f'{hour}:{minute:02}:{sec:02}.{frac:02}'
    return f'{hour:02}:{minute:02}:{sec:02},{frac:03}'


def save_srt(path, cues):
    """Save the editable times as entered, before the global playback delay."""
    records = []
    for i, cue in enumerate(validate_cues(cues), 1):
        start = round(cue['start'] * 1000)
        end = max(start+1, round(cue['end'] * 1000))
        records.append(f"{i}\n{_timestamp(start)} --> {_timestamp(end)}\n{cue['text']}\n")
    Path(path).write_text('\n'.join(records), encoding='utf-8-sig')


def _color(rgb, opacity=100):
    alpha = round(255 * (1 - opacity/100))
    return f'&H{alpha:02X}{rgb[5:]}{rgb[3:5]}{rgb[1:3]}'


@lru_cache(maxsize=1)
def _installed_fonts():
    """Map family names to installed files. Project strings are never font paths."""
    result = {}
    if os.name == 'nt':
        import winreg
        folder = Path(os.environ['WINDIR']) / 'Fonts'
        for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
            try:
                with winreg.OpenKey(hive, r'SOFTWARE\Microsoft\Windows NT\CurrentVersion\Fonts') as key:
                    for i in range(winreg.QueryInfoKey(key)[1]):
                        name, file, kind = winreg.EnumValue(key, i)
                        if kind != winreg.REG_SZ or not file.lower().endswith(('.ttf', '.ttc', '.otf')):
                            continue
                        name = re.sub(r'\s*\((TrueType|OpenType)\)$', '', name, flags=re.I)
                        for alias in name.casefold().split(' & '):
                            result[alias.removesuffix(' regular')] = str(folder / file)
            except OSError:
                continue
    return result


def _measure_text(style):
    """Estimate libass advances in script pixels once per distinct character."""
    fonts = _installed_fonts()
    family = style['font'].casefold()
    preferred = family + ' bold' if style['bold'] else family
    font = None
    for name in (preferred, family, 'arial bold' if style['bold'] else 'arial', 'arial'):
        if name in fonts:
            try:
                font = ImageFont.truetype(fonts[name], 512, layout_engine=ImageFont.Layout.BASIC)
                break
            except (OSError, ValueError):
                continue
    if font is None:
        font = ImageFont.load_default(size=512)
    scale = style['size'] / sum(font.getmetrics())
    if style['bold'] and preferred not in fonts:
        scale *= 1.08

    @lru_cache(maxsize=2048)
    def advance(ch):
        if unicodedata.combining(ch):
            return 0
        width = font.getlength(ch) * scale
        # A fallback CJK glyph may be wider than the primary font's missing glyph.
        if unicodedata.east_asian_width(ch) in ('W', 'F'):
            width = max(width, style['size'])
        return width

    return advance


def _fit_lines(text, advance, limit, size):
    """Retain deliberate breaks when they fit, otherwise balance at a word boundary."""
    lines = text.splitlines()
    if len(lines) <= 2 and all(sum(map(advance, line)) <= limit for line in lines):
        return text, size
    flat = ' '.join(lines)
    widths = [0.]
    for ch in flat:
        widths.append(widths[-1] + advance(ch))
    if widths[-1] <= limit:
        return flat, size
    # Try normal word boundaries first. A string without spaces may be CJK or a URL.
    edges = [(m.start(), m.end()) for m in re.finditer(r'\s+', flat)]
    if not edges:
        edges = [(i, i) for i in range(1, len(flat)) if not unicodedata.combining(flat[i])
                 and flat[i] not in ('\u200d', '\ufe0f') and flat[i-1] != '\u200d']
    widest = widths[-1]
    if edges:
        widest, left, right = min((max(widths[i], widths[-1]-widths[j]), i, j) for i, j in edges)
        flat = flat[:left] + '\n' + flat[right:]
    return flat, min(size, size * limit / max(1, widest))


def _visible_cues(cues):
    """Compose overlaps as a single caption, without changing the editable timings."""
    if all(a['end'] <= b['start'] for a, b in zip(cues, cues[1:])):
        yield from cues
        return
    edges = []
    for i, cue in enumerate(cues):
        edges.extend(((cue['start'], True, i), (cue['end'], False, i)))
    active = {}
    previous = 0
    for t, start, i in sorted(edges):
        if t > previous and active:
            yield dict(start=previous, end=t, text='\n'.join(active.values()))
        if start:
            active[i] = cues[i]['text']
        else:
            del active[i]
        previous = t


def write_ass(path, cues, style, width, height, offset=0.0):
    """Place text in a 1080-unit coordinate space shared by preview and export."""
    s = validate_style(style)
    shift = s['delay'] - _number(offset, 'thời điểm xem', -math.inf)
    w, h = round(1080 * width/height), 1080
    x, y = round(w*s['x']/100), round(h*s['y']/100)
    margin = round(w*(100-s['width'])/200)
    fill = _color(s['color'])
    outline = _color(s['outline_color'])
    box = _color(s['box_color'], s['box_opacity'])
    # libass BorderStyle 4 uses BackColour as one fitted box around all lines,
    # Shadow as padding, and still allows a separate stroke on the letters.
    header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {w}
PlayResY: {h}
WrapStyle: {2 if s['two_lines'] else 1}
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Cap,{s['font']},{s['size']},{fill},{fill},{outline},{box},{-int(s['bold'])},0,0,0,100,100,0,0,4,{s['outline']},{s['padding']},5,{margin},{margin},0,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    events = [header]
    rows = validate_cues(cues)
    if s['two_lines'] and rows:
        advance = _measure_text(s)
        # Leave space for the stroke and fitted background at the frame edges.
        edge = 2 * (min(x, w - x) - s['padding'] - s['outline'])
        limit = max(1, min(w * s['width'] / 100, max(edge, w * .05)) * .985)
        rows = _visible_cues(rows)
    last_end = 0
    for cue in rows:
        if cue['end'] + shift <= 0:
            continue
        start = max(0, round((cue['start'] + shift)*100))
        end = round((cue['end'] + shift)*100)
        if s['two_lines']:
            # ASS timestamps have centisecond precision. A rounding error at a
            # seek boundary must not resurrect an expired cue over the next one.
            if end <= 0 and cue['start'] + shift < 0:
                continue
            start = max(start, last_end)
        end = max(start+1, end)
        last_end = end
        # No ASS override blocks or control escapes supplied by the project.
        text = cue['text']
        resize = ''
        if s['two_lines']:
            text, size = _fit_lines(text, advance, limit, s['size'])
            if size < s['size']:
                resize = f'\\fs{max(1, size):.2f}'
        text = text.translate(_ASS_TEXT)
        events.append(f'Dialogue: 0,{_timestamp(start, True)},{_timestamp(end, True)},Cap,,0,0,0,,'
                      f'{{\\pos({x},{y}){resize}}}{text}\n')
    Path(path).write_text(''.join(events), encoding='utf-8-sig')
