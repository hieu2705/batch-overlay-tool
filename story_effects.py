"""One optional overlay controlled from the Source tab, editable like other layers."""
from copy import deepcopy
from pathlib import Path

from story_batch import plan_motion
from story_render import IMAGES, MAX_LAYERS, new_layer


GREEN = '#00FF00'
VIDEOS = {'.mp4', '.mov', '.mkv', '.webm', '.avi', '.m4v', '.gif', '.flv', '.wmv'}


def find_effect(project):
    return next((i for i, layer in enumerate(project['layers'])
                 if layer['kind'] == 'effect' and layer.get('quick_fx') is True), None)


def new_effect():
    return new_layer('effect', 'Lớp phủ', quick_fx=True, fit='cover', key=GREEN)


def set_effect(project, path, green=True):
    """Replace only the quick overlay, preserving edits made in the inspector."""
    path = Path(path)
    if path.suffix.lower() not in VIDEOS | IMAGES or not path.is_file():
        raise ValueError('Hãy chọn một tệp video hoặc ảnh hiệu ứng có trên máy.')
    layers = project['layers']
    index = find_effect(project)
    if index is None:
        if len(layers) >= MAX_LAYERS:
            raise ValueError(f'Đã đủ {MAX_LAYERS} lớp. Hãy bỏ bớt một lớp hiệu ứng.')
        index = len(layers)
        layers.append(new_effect())
    layer = layers[index]
    key = GREEN if green else ('' if layer['key'].upper() == GREEN else layer['key'])
    layer.update(path=str(path.absolute()), enabled=True, key=key)
    return index


def remove_effect(project):
    index = find_effect(project)
    if index is not None:
        del project['layers'][index]


def with_effect_file(data, path, green=True):
    """Change the file for one queued set, retaining individual keying and placement."""
    result = deepcopy(data)
    for item in result['jobs']:
        p = item['project']
        index = find_effect(p)
        old = p['layers'][index].copy() if index is not None else None
        key = green if old is None else old['key'].upper() == GREEN
        position = set_effect(p, path, green=key)
        if old != p['layers'][position]:
            item['status'] = ''
            item.pop('queue_file', None)
    result['fx_folder'] = str(Path(path).absolute().parent)
    return result


def share_effect(data):
    current = data['jobs'][data['index']]['project']
    index = find_effect(current)
    if index is None or not current['layers'][index]['path']:
        raise ValueError('Chọn hiệu ứng phủ trước khi áp dụng cho tất cả.')
    source = current['layers'][index]
    if not Path(source['path']).is_file():
        raise ValueError('Không tìm thấy tệp hiệu ứng đã chọn.')
    motion = next((m for m in current['motions'] if m['name'] == source['motion']), None)
    if source['motion'] and not motion:
        raise ValueError('Không tìm thấy chuyển động của lớp phủ.')
    changes = []
    for n, item in enumerate(data['jobs'], 1):
        p = item['project']
        if p is current:
            continue
        i = find_effect(p)
        if i is None and len(p['layers']) >= MAX_LAYERS:
            raise ValueError(f'Dòng {n} đã đủ {MAX_LAYERS} lớp. Hãy bỏ bớt một lớp hiệu ứng.')
        copy = deepcopy(source)
        copy['motion'], extra = plan_motion(p['motions'], motion, n)
        changes.append((item, i, copy, extra))
    for item, i, copy, extra in changes:
        p = item['project']
        if extra:
            p['motions'].append(extra)
        if i is None:
            p['layers'].append(copy)
        else:
            p['layers'][i] = copy
        item['status'] = ''
