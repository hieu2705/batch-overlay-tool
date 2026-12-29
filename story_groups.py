"""Folder sets for the Làm ảnh queue. Each entry owns a complete story session."""
from copy import deepcopy
import json
from pathlib import Path, PureWindowsPath
import re
import unicodedata

import story_batch as batch
from story_pairs import scan_pairs
import story_render as engine


def _label(name):
    # Accept both Windows folder names such as "anh" and Vietnamese "Ảnh".
    text = unicodedata.normalize('NFD', name.casefold().replace('đ', 'd'))
    return ''.join(c for c in text if c.isalnum())


def _has_inputs(root):
    names = {_label(p.name) for p in root.iterdir() if p.is_dir()}
    return {'nguon', 'anh'} <= names


def discover(parent):
    """Inspect only this folder and its immediate children. Never search recursively."""
    parent = Path(parent).resolve()
    if _has_inputs(parent):
        return [parent]
    roots = []
    for child in parent.iterdir():
        if child.name.startswith('.') or _label(child.name) == 'clip':
            continue
        try:
            if child.is_dir() and _has_inputs(child):
                roots.append(child)
        except OSError:
            # An unrelated, inaccessible sibling must not hide the usable sets.
            continue

    def natural(path):
        return [int(s) if s.isdecimal() else s for s in re.split(r'(\d+)', path.name.casefold())], path.name

    return sorted(roots, key=natural)


def folders_for(root, use_subs=True):
    """Prefer a dedicated subtitle directory, then sidecars in the video folder."""
    root = Path(root).resolve()
    dirs = [p for p in root.iterdir() if p.is_dir()]

    def choose(label, aliases, fallback=None):
        matches = [p for p in dirs if _label(p.name) in aliases]
        if len(matches) > 1:
            raise ValueError(f'{root.name} có nhiều thư mục {label}. Chọn thủ công trong tab Nguồn.')
        if not matches and fallback is None:
            raise ValueError(f'{root.name} thiếu thư mục {label}.')
        return str(matches[0]) if matches else fallback

    video = choose('nguồn', {'nguon'})
    image = choose('ảnh', {'anh'})
    subs = choose('phụ đề', {'sub', 'phude', 'srt'}, video) if use_subs else ''
    return [video, image, subs]


def output_for(root):
    return Path(root).resolve() / 'clip'


def key(group):
    """Use the video folder even when the video was picked by hand."""
    data = group['data']
    folder = data['folders'][0]
    if folder:
        return Path(folder).resolve()
    for item in data['jobs']:
        source = item['project']['source']
        if source.strip():
            return Path(source).parent.resolve()
    raise ValueError('Chưa chọn video nguồn.')


def _sources(group):
    dirs = {Path(row['project']['source']).parent for row in group['data']['jobs']
            if row['project']['source'].strip()}
    if not dirs:
        raise ValueError('Chưa chọn video nguồn.')
    return {key(group), *(d.resolve() for d in dirs)}


def set_output(group, output):
    """Change all rows only after checking the proposed output directory."""
    if not isinstance(output, (str, Path)) or not str(output).strip():
        raise ValueError('Chọn thư mục xuất cho bộ này.')
    dest = Path(str(output).strip()).resolve()
    if dest.is_file() or dest in _sources(group):
        raise ValueError('Chọn thư mục xuất riêng, khác thư mục video nguồn.')
    group['output'] = str(dest)
    for item in group['data']['jobs']:
        item['project']['output_dir'] = str(dest)


def _new_group(data, output):
    group = dict(data=batch.validate_session(data))
    folder = key(group)
    group['name'] = (folder.parent.name if _label(folder.name) == 'nguon' else '') or folder.name or str(folder)
    set_output(group, output)
    return group


def capture(data, output):
    """Freeze current media choices, edited cues, motion and render settings."""
    group = _new_group(deepcopy(data), output)
    for item in group['data']['jobs']:
        item['status'] = ''
        item.pop('queue_file', None)
    return group


def build_group(root, project, use_subs=True):
    folders = folders_for(root, use_subs)
    pairs = scan_pairs(*folders)
    if not pairs:
        raise ValueError(f'{Path(root).name} chưa có video nguồn.')
    jobs = batch.from_pairs(pairs, project)
    for item in jobs:
        item['project']['subtitles']['enabled'] = use_subs
    index = next((i for i, item in enumerate(jobs) if not item['error']), 0)
    data = batch.session()
    data.update(folders=folders, jobs=jobs, index=index)
    return _new_group(data, output_for(root))


def repair_missing(group):
    """Fill only missing partners for known source paths, preserving edits and exports."""
    data = group['data']
    videos, images, subs = data['folders']
    if not videos or not images:
        return 0
    pairs = {Path(pair['source']): pair for pair in scan_pairs(videos, images, subs)}
    repaired = 0
    for item in data['jobs']:
        if item.get('queue_file') or not batch.problem(item):
            continue
        p = item['project']
        pair = pairs.get(Path(p['source']))
        if not pair or pair['number'] is None:
            continue
        photo = p['layers'][0]
        if not Path(photo['path']).is_file() and pair['image']:
            photo['path'] = pair['image']
        cues = p['subtitles']['cues']
        if subs and not cues and not Path(item['subtitle']).is_file() and pair['subtitle']:
            item.update(subtitle=pair['subtitle'], pending=True)
        # Never replace a manually chosen file or existing captions. Clear the
        # original pairing error only after both partners are accounted for.
        if (not pair['error'] and Path(photo['path']).is_file()
                and (not subs or cues or Path(item['subtitle']).is_file())
                and not item['error'].startswith('Lỗi phụ đề')):
            item['error'] = ''
            if not batch.problem(item):
                item['status'] = ''
                repaired += 1
        elif item['error'] and pair['error']:
            item['error'] = pair['error']
    return repaired


def validate_queue(groups):
    if not isinstance(groups, list):
        raise ValueError('Danh sách bộ thư mục không hợp lệ.')
    videos, sources, outputs = set(), set(), set()
    try:
        for group in groups:
            if not isinstance(group['name'], str) or not group['name'].strip():
                raise ValueError('Tên bộ thư mục không hợp lệ.')
            output = group['output']
            if not isinstance(output, str) or not Path(output).is_absolute():
                raise ValueError('Đường dẫn thư mục xuất không hợp lệ.')
            data = batch.validate_session(group['data'])
            for item in data['jobs']:
                if item['project']['output_dir'] != output:
                    raise ValueError('Các video trong cùng bộ phải có chung thư mục xuất.')
                name = item.get('queue_file', '')
                if not isinstance(name, str) or (name and (
                        PureWindowsPath(name).name != name or name.endswith((' ', '.'))
                        or re.search(r'[<>:"|?*\x00-\x1f]', name))):
                    raise ValueError('Tên tệp đã xuất không hợp lệ.')
            folder = key(group)
            if folder in videos:
                raise ValueError(f'Thư mục nguồn “{folder}” đã có trong hàng đợi.')
            videos.add(folder)
            sources.update(_sources(group))
            outputs.add(Path(output).resolve())
    except (KeyError, AttributeError, IndexError, TypeError) as exc:
        raise ValueError('Bộ thư mục trong hàng đợi không hợp lệ.') from exc
    if outputs & sources:
        raise ValueError('Thư mục xuất trùng với thư mục video nguồn trong hàng đợi.')
    return groups


def save_queue(groups, path):
    engine.save_json(dict(format='story-groups-1', groups=validate_queue(groups)), path)


def read_queue(path):
    try:
        document = json.loads(Path(path).read_text(encoding='utf-8-sig'))
    except FileNotFoundError:
        return []
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError('Không đọc được tệp hàng đợi bộ thư mục.') from exc
    if not isinstance(document, dict) or document.get('format') != 'story-groups-1':
        raise ValueError('Tệp hàng đợi bộ thư mục không đúng định dạng.')
    return validate_queue(document.get('groups'))
