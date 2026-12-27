"""Read linear, centred Premiere Motion tracks without loading Adobe plug-ins.

Each channel is a list of (seconds, value) pairs. One point is constant, and
otherwise the last time is the loop length. Only numbers reach filter expressions.
"""
from dataclasses import dataclass
import math
from pathlib import Path
import xml.etree.ElementTree as ET


_TICKS = 254_016_000_000
_MAX_FILE = 4 * 1024 * 1024
_MAX_TIME = 7 * 86400
_MAX_POINTS = 32  # after collapsing repeated triangle cycles


def _number(value, low, high):
    if type(value) not in (float, int) or not low <= value <= high:
        raise ValueError(f'Giá trị chuyển động phải nằm trong khoảng {low} – {high}.')
    return float(value)


def _track(points, low, high):
    if not isinstance(points, (list, tuple)) or not 1 <= len(points) <= _MAX_POINTS:
        raise ValueError(f'Cần 1 đến {_MAX_POINTS} mốc chuyển động sau khi rút gọn các chu kỳ lặp.')
    result = []
    for point in points:
        if not isinstance(point, (list, tuple)) or len(point) != 2:
            raise ValueError('Mỗi mốc cần có thời gian và giá trị.')
        time = _number(point[0], 0, _MAX_TIME)
        if (not result and time != 0) or (result and time <= result[-1][0]):
            raise ValueError('Thời gian mốc phải tăng dần từ 0.')
        result.append((time, _number(point[1], low, high)))
    return tuple(result)


def _sample(points, t):
    for (left, a), (right, b) in zip(points, points[1:]):
        if t <= left:
            return a
        if t < right:
            return a + (b - a) * ((t - left) / (right - left))
    return points[-1][1]


def _expression(points, clock):
    if len(points) == 1:
        return str(points[0][1])
    phase = f'mod(max(0,({clock})),{points[-1][0]})'
    if len(points) == 3 and points[0][1] == points[2][1] and 2 * points[1][0] == points[2][0]:
        a, b = points[0][1], points[1][1]
        return f'({a}+({b-a})*(1-abs({phase}/{points[1][0]}-1)))'

    def segment(i, j):
        if i + 1 == j:
            start, a = points[i]
            end, b = points[j]
            return f'({a}+({b-a})*({phase}-{start})/{end-start})'
        mid = (i + j) // 2
        return f'if(lt({phase},{points[mid][0]}),{segment(i,mid)},{segment(mid,j)})'
    return segment(0, len(points)-1)


@dataclass(frozen=True)
class Motion:
    name: str
    duration: float
    scale: tuple = ((0, 1),)
    rotation: tuple = ((0, 0),)

    def __post_init__(self):
        if (not isinstance(self.name, str) or not self.name.strip() or len(self.name) > 160
                or not self.name.isprintable()):
            raise ValueError('Tên chuyển động không hợp lệ.')
        object.__setattr__(self, 'duration', _number(self.duration, 0.001, _MAX_TIME))
        object.__setattr__(self, 'scale', _track(self.scale, .01, 10))
        object.__setattr__(self, 'rotation', _track(self.rotation, -3600, 3600))

    def at(self, t):
        """Return scale multiplier and clockwise degrees at layer-local time t."""
        def value(points):
            return _sample(points, max(0, t) % points[-1][0]) if len(points) > 1 else points[0][1]
        return value(self.scale), value(self.rotation)

    def expressions(self, time_expr):
        """time_expr is supplied by the render engine, never by a project file."""
        return _expression(self.scale, time_expr), _expression(self.rotation, time_expr)

    def to_dict(self):
        return dict(name=self.name, duration=self.duration,
                    scale=list(map(list, self.scale)), rotation=list(map(list, self.rotation)))

    @classmethod
    def from_dict(cls, data):
        if not isinstance(data, dict) or set(data) != {'name', 'duration', 'scale', 'rotation'}:
            raise ValueError('Dữ liệu chuyển động không hợp lệ.')
        return cls(**data)


def builtin_motions():
    zoom = ((0, 1), (3, 1.25), (6, 1))
    tilt = ((0, 0), (0.75, 2), (1.5, 0))
    return [Motion('Rung nhẹ', 1.5, rotation=tilt),
            Motion('Rung và phóng', 6, zoom, tilt),
            Motion('Phóng gần và thu lại', 6, zoom)]


def _read_channel(param, start, duration, divisor):
    if param.findtext('IsTimeVarying') != 'true':
        return ((0, float(_static(param)) / divisor),)
    points = []
    for entry in param.findtext('Keyframes', '').split(';'):
        if not entry.strip():
            continue
        fields = entry.split(',')
        if len(fields) < 2 or any(float(v) != 0 for v in fields[2:4]):
            raise ValueError('Chỉ hỗ trợ các mốc chuyển động nội suy tuyến tính.')
        t = (int(fields[0]) - start) / _TICKS
        v = float(fields[1]) / divisor
        if not math.isfinite(v) or (points and t <= points[-1][0]):
            raise ValueError('Mốc thời gian bị trùng, sai thứ tự hoặc chứa giá trị không hợp lệ.')
        points.append((t, v))
        if t >= duration:
            break
    if not points:
        raise ValueError('Thiếu mốc thời gian cho chuyển động.')

    # Presets may contain extra keys after the out point. Use only the keys
    # spanning the clip. Continue periodic channels at their original cadence.
    if len(points) >= 5 and points[0][0] == 0 and points[-1][0] >= duration:
        step = points[1][0]
        if all(abs(t-i*step) < 1e-7 and v == points[i % 2][1] for i, (t, v) in enumerate(points)):
            return tuple(points[:3])
    clipped = [(0, _sample(points, 0))]
    clipped.extend((t, v) for t, v in points if 0 < t < duration)
    clipped.append((duration, _sample(points, duration)))
    return clipped[:1] if all(v == clipped[0][1] for _, v in clipped) else clipped


def _static(param):
    frame = param.findtext('StartKeyframe', '').split(',')
    return (frame[1] if len(frame) >= 2 else param.findtext('CurrentValue', '')).strip()


def _read_item(item, objects):
    def resolve(ref, tag):
        obj = objects.get(ref.get('ObjectRef')) if ref is not None else None
        if obj is None or obj.tag != tag:
            raise ValueError(f'Thiếu thành phần {tag}.')
        return obj

    name = item.findtext('TreeItemBase/Name', '').strip()
    group = resolve(item.find('TreeItemBase/Data'), 'FilterPresetItem')
    refs = group.findall('FilterPresets/FilterPreset')
    if len(refs) != 1:
        raise ValueError('Mỗi preset chỉ được chứa một hiệu ứng Motion.')
    preset = resolve(refs[0], 'FilterPreset')
    component = resolve(preset.find('Component'), 'VideoFilterComponent')
    if (preset.findtext('FilterMatchName') != 'AE.ADBE Motion'
            or component.findtext('MatchName') != 'AE.ADBE Motion'
            or component.findtext('Component/Bypass') == 'true'):
        raise ValueError('Chỉ hỗ trợ hiệu ứng Motion đang bật.')
    if float(preset.findtext('Speed', '1')) != 1 or preset.findtext('Type', '0') != '0':
        raise ValueError('Chưa hỗ trợ kiểu neo thời gian hoặc tốc độ của preset này.')
    start = int(preset.findtext('AnchorInPoint', ''))
    duration = (int(preset.findtext('AnchorOutPoint', '')) - start) / _TICKS
    channels = {}
    for ref in component.findall('Component/Params/Param'):
        p = objects.get(ref.get('ObjectRef'))
        if p is None or p.tag not in ('PointComponentParam', 'VideoComponentParam'):
            raise ValueError('Thiếu thông số Motion.')
        label = p.findtext('Name', '').strip()
        varying = p.findtext('IsTimeVarying') == 'true'
        if label in ('Scale', 'Rotation'):
            if label.lower() in channels:
                raise ValueError(f'Trùng thông số {label}.')
            channels[label.lower()] = _read_channel(p, start, duration, 100 if label == 'Scale' else 1)
        elif varying:
            raise ValueError(f'Chưa hỗ trợ chuyển động {label}.')
        elif label in ('Position', 'Anchor Point'):
            if tuple(map(float, _static(p).replace(',', ':').split(':'))) != (.5, .5):
                raise ValueError('Chỉ hỗ trợ Position và Anchor Point ở giữa khung.')
        elif label == 'Uniform Scale' or (not label and p.findtext('ParameterID') == '4'):
            if _static(p).lower() not in ('true', '1'):
                raise ValueError('Cần bật Uniform Scale.')
        elif label == 'Scale Width':
            continue  # inactive with uniform scale
        elif label != 'Anti-flicker Filter' or float(_static(p)) != 0:
            raise ValueError(f'Chưa hỗ trợ thông số Motion “{label}”.')
    if not channels:
        raise ValueError('Không tìm thấy Scale hoặc Rotation.')
    return Motion(name, duration, **channels)


def load_motions(path):
    """Load a UTF-8 .prfpset locally, rejecting DTDs, unsupported effects and bad links."""
    with Path(path).open('rb') as stream:
        raw = stream.read(_MAX_FILE + 1)
    if len(raw) > _MAX_FILE:
        raise ValueError('Preset lớn hơn 4 MiB.')
    try:
        xml = raw.decode('utf-8-sig')
        if '\0' in xml or '<!DOCTYPE' in xml or '<!ENTITY' in xml:
            raise ValueError('Preset chứa khai báo XML không được hỗ trợ.')
        root = ET.fromstring(xml)
    except (ET.ParseError, UnicodeError) as exc:
        raise ValueError('Cần tệp preset Premiere XML mã hóa UTF-8.') from exc
    items = root.findall('TreeItem')
    if root.tag != 'PremiereData' or not 1 <= len(items) <= 256:
        raise ValueError('Cần tệp .prfpset chứa 1 đến 256 mục Motion.')
    objects = {}
    for node in root:
        key = node.get('ObjectID')
        if key:
            if key in objects:
                raise ValueError('Preset có mã đối tượng bị trùng.')
            objects[key] = node
    motions = []
    for item in items:
        try:
            motions.append(_read_item(item, objects))
        except (ValueError, OverflowError) as exc:
            name = item.findtext('TreeItemBase/Name', '')[:80]
            raise ValueError(f'Không nhập được preset “{name}”. {str(exc)[:200]}') from exc
    return motions
