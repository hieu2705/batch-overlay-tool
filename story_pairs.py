"""Match local story inputs by a numeric key in each filename, never by row order."""
from collections import Counter, defaultdict
from pathlib import Path
import re
import unicodedata


_VIDEO = {'.mp4', '.mov', '.mkv', '.avi', '.webm', '.m4v', '.flv', '.wmv'}
_IMAGE = {'.jpeg', '.jpg', '.png', '.webp', '.bmp', '.tif', '.tiff'}
_CAPTION = {'.srt', '.vtt', '.ass', '.ssa'}

# Resolution, frame rate and codec labels do not identify an episode.
_TECH = re.compile(
    r'(?<![^\W_])(?:\d{2,5}\s*[x×]\s*\d{2,5}|[248]k|[0-9]{3,4}[pi]|'
    r'\d{1,3}(?:[.,]\d+)?\s*fps|[hx]\.?26[45]|av1|vp9)(?![^\W_])')
_LANGUAGE = re.compile(r'\.[a-z]{2,3}(?:[-_][a-z0-9]{2,8}){0,2}$')


def _stem(file):
    return unicodedata.normalize('NFC', file.stem).casefold()


def _numbers(file):
    # A leading episode ID wins over years, prices and other numbers in the title.
    # Keep the single-number fallback for older names such as "Tập 03 (1080p)".
    stem = _stem(file).lstrip()
    prefix = re.match(r'\d+', stem)
    if prefix and not _TECH.match(stem):
        return {int(prefix[0])}
    return {int(digits) for digits in re.findall(r'\d+', _TECH.sub(' ', stem))}


def _files(folder, extensions, label):
    if not folder or not str(folder).strip():
        raise ValueError(f'Chọn thư mục {label}.')
    try:
        root = Path(folder).resolve()
        return [f for f in root.iterdir() if f.suffix.casefold() in extensions
                and not f.name.startswith('._') and f.is_file()]
    except OSError as exc:
        raise ValueError(f'Không đọc được thư mục {label} “{folder}”.') from exc


def _index(files):
    grouped = defaultdict(list)
    for f in files:
        keys = _numbers(f)
        if len(keys) == 1:
            grouped[keys.pop()].append(f)
    return grouped


def _pick(files, kind, number, errors):
    if len(files) == 1:
        return str(files[0])
    if not files:
        errors.append(f'Thiếu {kind} số {number}')
    else:
        errors.append(f'Trùng {kind} số {number} ({len(files)} tệp)')
    return ''


def scan_pairs(video_dir, image_dir, subtitle_dir=''):
    """Return one row per video, including errors. Only immediate files are scanned.

    Prefer a leading ID, ignoring zero padding. Otherwise require a single
    distinct number. Match subtitles by full stem, then localized stem, then ID.
    """
    videos = _files(video_dir, _VIDEO, 'video nguồn')
    images = _index(_files(image_dir, _IMAGE, 'ảnh'))
    subtitles = _files(subtitle_dir, _CAPTION, 'phụ đề') if subtitle_dir else []
    sub_stems = defaultdict(list)
    localized = defaultdict(list)
    for f in subtitles:
        stem = _stem(f)
        sub_stems[stem].append(f)
        language = _LANGUAGE.search(stem)
        if language:
            localized[stem[:language.start()]].append(f)
    sub_numbers = _index(subtitles)

    keys = {video: _numbers(video) for video in videos}
    counts = Counter(n for nums in keys.values() if len(nums) == 1 for n in nums)
    rows = []
    for video, nums in keys.items():
        number = next(iter(nums)) if len(nums) == 1 else None
        errors = []
        image = subtitle = ''
        if not nums:
            errors.append('Tên video thiếu số thứ tự')
        elif number is None:
            errors.append('Tên video có nhiều số khác nhau')
        elif counts[number] > 1:
            errors.append(f'Trùng số video {number} ({counts[number]} tệp)')
        else:
            image = _pick(images.get(number, ()), 'ảnh', number, errors)
            if subtitle_dir:
                stem = _stem(video)
                candidates = sub_stems.get(stem) or localized.get(stem) or sub_numbers.get(number, ())
                subtitle = _pick(candidates, 'phụ đề', number, errors)
        rows.append(dict(number=number, source=str(video), image=image,
                         subtitle=subtitle, error=' • '.join(errors)))
    rows.sort(key=lambda r: (r['number'] is None, r['number'], r['source'].casefold(), r['source']))
    return rows
