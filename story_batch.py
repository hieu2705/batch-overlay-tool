"""Keep each video's own media and subtitles when sharing a visual layout."""
from copy import deepcopy
import json
from pathlib import Path

from story_captions import load_cues
from story_render import default_project, validate, save_json


def job(project=None):
    return dict(project=project or default_project(), number=None, subtitle='', pending=False,
                error='', status='')


def session(motions=()):
    """A blank workspace can keep imported Effects without selecting any of them."""
    item = job()
    library = item['project']['motions']
    existing = {m['name'] for m in library}
    library.extend(deepcopy(m) for m in motions if m['name'] not in existing)
    return dict(format='story-1', folders=['', '', ''], index=0, jobs=[item])


def validate_session(data):
    if not isinstance(data.get('fx_folder', ''), str) or '\x00' in data.get('fx_folder', ''):
        raise ValueError('Thư mục hiệu ứng không hợp lệ.')
    if data.get('format') != 'story-1' or not isinstance(data['folders'], list) or len(data['folders']) != 3 or not all(
            isinstance(path, str) for path in data['folders']):
        raise ValueError('Dự án không đúng định dạng.')
    if not isinstance(data['jobs'], list) or type(data['index']) is not int or not 0 <= data['index'] < len(data['jobs']):
        raise ValueError('Danh sách video không hợp lệ.')
    for item in data['jobs']:
        validate(item['project'])
        if (not all(isinstance(item[k], str) for k in ('subtitle', 'error', 'status'))
                or not isinstance(item['pending'], bool) or type(item['number']) not in (int, type(None))):
            raise ValueError('Thông tin ghép cặp không hợp lệ.')
    return data


def read_session(path):
    try:
        data = json.loads(Path(path).read_text(encoding='utf-8-sig'))
        return validate_session(data)
    except (KeyError, AttributeError, IndexError, TypeError, json.JSONDecodeError) as exc:
        raise ValueError('Tệp dự án bị lỗi hoặc không đúng định dạng.') from exc


def save_session(data, path):
    save_json(validate_session(data), path)


def template(project):
    # Exclude potentially thousands of cues when preparing every new row.
    p = dict(project, subtitles=dict(project['subtitles'], cues=[]))
    return deepcopy(p)


def from_pairs(pairs, project):
    jobs = []
    for pair in pairs:
        p = template(project)
        p['source'] = pair['source']
        p['layers'][0]['path'] = pair['image']
        item = job(p)
        item.update(number=pair['number'], subtitle=pair['subtitle'], pending=bool(pair['subtitle']),
                    error=pair['error'])
        jobs.append(item)
    return jobs


def resolve_subtitles(item):
    if item['pending']:
        item['project']['subtitles']['cues'] = load_cues(item['subtitle'])
        item['pending'] = False


def share_layout(data):
    current = data['jobs'][data['index']]['project']
    for item in data['jobs']:
        own = item['project']
        if own is current:
            continue
        shared = template(current)
        shared['source'] = own['source']
        shared['layers'][0]['path'] = own['layers'][0]['path']
        shared['subtitles']['cues'] = own['subtitles']['cues']
        item.update(project=shared, status='')


def share_subtitles(data, source=None):
    """Share display settings without loading or replacing any video's cues."""
    current = source if source is not None else data['jobs'][data['index']]['project']['subtitles']
    style = {'two_lines': True, **current['style']}
    for i, item in enumerate(data['jobs']):
        if source is None and i == data['index']:
            continue
        own = item['project']['subtitles']
        if own['enabled'] != current['enabled'] or {'two_lines': True, **own['style']} != style:
            item['status'] = ''
            item.pop('queue_file', None)
        own.update(enabled=current['enabled'], style=deepcopy(style))


def plan_motion(motions, preset, row):
    """Resolve a preset without mutating the destination until all rows pass."""
    if not preset:
        return '', None
    existing = {m['name']: m for m in motions}
    name = target = preset['name']
    n = 1
    while target == 'Không' or (target in existing and existing[target] != dict(preset, name=target)):
        n += 1
        target = f'{name[:150]} ({n})'
    if target in existing:
        return target, None
    if len(motions) >= 256:
        raise ValueError(f'Dòng {row} đã có đủ 256 chuyển động. Không thể thêm “{target}”.')
    return target, deepcopy(dict(preset, name=target))


def share_photo_motion(data):
    """Apply only the active photo's motion controls, preserving other layers' presets."""
    current = data['jobs'][data['index']]['project']
    photo = current['layers'][0]
    controls = {k: photo[k] for k in ('speed', 'zoom', 'shake')}
    name = photo['motion']
    preset = next((m for m in current['motions'] if m['name'] == name), None)
    if name and preset is None:
        raise ValueError(f'Không tìm thấy chuyển động “{name}” của ảnh đang chọn.')

    # Resolve every collision and check every limit before changing any row.
    changes = []
    for i, item in enumerate(data['jobs']):
        if i == data['index']:
            continue
        project = item['project']
        motions = project['motions']
        target, addition = plan_motion(motions, preset, i+1)
        changes.append((item, project['layers'][0], motions, target, addition))

    for item, layer, motions, target, addition in changes:
        if addition:
            motions.append(addition)
        layer.update(motion=target, **controls)
        item['status'] = ''


def problem(item):
    p = item['project']
    if item['error']:
        return item['error']
    if not p['source'] or not Path(p['source']).is_file():
        return 'Thiếu video nguồn'
    photo = p['layers'][0]
    if photo['enabled'] and (not photo['path'] or not Path(photo['path']).is_file()):
        return 'Thiếu ảnh nền'
    if not photo['enabled'] and not p['layers'][1]['enabled']:
        return 'Chưa bật ảnh hoặc hình video'
    for layer in p['layers'][2:]:
        if layer['enabled'] and layer['path'] and not Path(layer['path']).is_file():
            return 'Thiếu tệp ' + layer['name']
    if p['subtitles']['enabled'] and item['pending'] and not Path(item['subtitle']).is_file():
        return 'Thiếu phụ đề'
    return ''


def next_output(directory, project, reserved: set[Path] | None = None):
    """Optionally reserve the name until the rest of the queue has been assigned."""
    stem = Path(project['source']).stem + '_anh'
    candidate = Path(directory) / (stem + '.mp4')
    i = 1
    while (reserved is not None and candidate in reserved) or candidate.exists():
        i += 1
        candidate = Path(directory) / f'{stem}_{i}.mp4'
    if reserved is not None:
        reserved.add(candidate)
    return candidate
