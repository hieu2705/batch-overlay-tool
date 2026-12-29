"""Story queue tests using isolated, numbered video, picture and subtitle folders."""
import array
from copy import deepcopy
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import patch

from PIL import Image

import story_batch as batch
import story_render
from premiere_motion import Motion
from story_pairs import scan_pairs


FFMPEG = shutil.which('ffmpeg')
FFPROBE = shutil.which('ffprobe')


def _ffmpeg(*args):
    return subprocess.check_output([FFMPEG, '-nostdin', '-v', 'error', *args],
                                   timeout=20, creationflags=story_render.NOWIN)


class StoryBatchTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.videos, self.photos, self.subs = [self.root / n for n in ('nguồn', 'ảnh', 'phụ đề')]
        self.folders = [str(d) for d in (self.videos, self.photos, self.subs)]
        for d in (self.videos, self.photos, self.subs):
            d.mkdir()
        for name in ('002.mp4', '001.mp4'):
            (self.videos / name).touch()
        for name in ('1.jpg', '2.png'):
            (self.photos / name).touch()
        (self.subs / '001.srt').write_text(
            '1\n00:00:00,080 --> 00:00:00,480\nĐầu tiên\n', encoding='utf-8')
        (self.subs / '002.srt').write_text(
            '1\n00:00:00,560 --> 00:00:00,920\nThứ hai\n', encoding='utf-8')

    def scan(self):
        data = batch.session()
        base = story_render.default_project()
        base['subtitles']['cues'] = [dict(start=0., end=1., text='Không dùng lại')]
        data.update(folders=self.folders, jobs=batch.from_pairs(scan_pairs(*self.folders), base))
        return data

    def test_resolve_only_once_then_share_without_replacing_media_or_edits(self):
        with patch.object(batch, 'load_cues', wraps=batch.load_cues) as load:
            data = self.scan()
            first, second = data['jobs']
            self.assertTrue(all(j['pending'] and not j['project']['subtitles']['cues']
                                for j in data['jobs']))
            load.assert_not_called()
            batch.resolve_subtitles(first)
            first['project']['subtitles']['cues'][0]['text'] = 'Đã sửa'
            batch.resolve_subtitles(first)
            load.assert_called_once_with(first['subtitle'])
            first['project']['layers'][2].update(x=79, opacity=64)
            first['project']['subtitles']['style']['color'] = '#FFE011'
            batch.share_layout(data)
            self.assertTrue(second['pending'])
            self.assertEqual(second['project']['subtitles']['cues'], [])
            load.assert_called_once()
            batch.resolve_subtitles(second)
            self.assertEqual(load.call_count, 2)
        data['index'] = 1
        self.assertEqual(second['project']['subtitles']['style']['color'], '#FFE011')
        self.assertEqual(second['project']['layers'][2]['x'], 79)
        second['project']['layers'][2]['x'] = 92
        self.assertEqual(first['project']['layers'][2]['x'], 79)
        batch.share_layout(data)
        self.assertEqual(first['project']['layers'][2]['x'], 92)
        for row, num, photo, text in ((first, 1, '1.jpg', 'Đã sửa'), (second, 2, '2.png', 'Thứ hai')):
            p = row['project']
            self.assertEqual(row['number'], num)
            self.assertEqual(Path(p['source']).name, f'{num:03}.mp4')
            self.assertEqual(Path(p['layers'][0]['path']).name, photo)
            self.assertEqual(Path(row['subtitle']).name, f'{num:03}.srt')
            self.assertEqual(p['subtitles']['cues'][0]['text'], text)
            self.assertEqual(batch.problem(row), '')

    def test_share_subtitles_preserves_edited_and_pending_media_and_other_settings(self):
        data = self.scan()
        data['jobs'].append(batch.job())
        data['index'] = 1
        edited, active, pending = data['jobs']
        batch.resolve_subtitles(edited)
        batch.resolve_subtitles(active)
        cues = edited['project']['subtitles']['cues']
        cues[0].update(text='Chỉnh riêng', end=.41)
        edited['project'].update(volume=32, trim_start=1, encoder='cpu')
        edited['project']['layers'][0].update(scale=140, mirror=True)
        edited['project']['layers'][2].update(path='hiệu ứng.mp4', opacity=21)
        pending.update(subtitle='chưa đọc.srt', pending=True, error='Thiếu ảnh')
        for item in data['jobs']:
            item['status'] = 'Xong'
        source = active['project']['subtitles']
        source['enabled'] = False
        source['style'].update(font='Tahoma', bold=True, size=48, color='#DDAA11',
                               x=42, y=76, width=70, delay=-.75, two_lines=False,
                               extra={'colors': ['#DDAA11']})
        expected = deepcopy(data)
        for i in (0, 2):
            row = expected['jobs'][i]
            row['status'] = ''
            row['project']['subtitles'].update(enabled=False, style=deepcopy(source['style']))
        with patch.object(batch, 'load_cues') as load:
            batch.share_subtitles(data)
            load.assert_not_called()
        self.assertEqual(data, expected)
        self.assertIs(edited['project']['subtitles']['cues'], cues)
        edited['project']['subtitles']['style']['delay'] = 10
        self.assertEqual(source['style']['delay'], -.75)
        self.assertEqual(pending['project']['subtitles']['style']['delay'], -.75)
        edited['project']['subtitles']['style']['extra']['colors'].clear()
        self.assertEqual(source['style']['extra']['colors'], ['#DDAA11'])
        self.assertEqual(pending['project']['subtitles']['style']['extra']['colors'], ['#DDAA11'])

    def test_share_subtitles_only_invalidates_changed_rows_and_defaults_legacy_style(self):
        data = self.scan()
        data['jobs'].extend([batch.job(), batch.job()])
        active, same, toggled, wrapped = data['jobs']
        source = active['project']['subtitles']['style']
        source.pop('two_lines', None)
        same['project']['subtitles']['style']['two_lines'] = True
        toggled['project']['subtitles']['enabled'] = False
        wrapped['project']['subtitles']['style']['two_lines'] = False
        for item in data['jobs']:
            item['status'] = 'Xong'
        before = deepcopy(active)
        batch.share_subtitles(data)
        self.assertEqual(active, before)
        self.assertEqual([r['status'] for r in data['jobs']], ['Xong', 'Xong', '', ''])
        for row in (same, toggled, wrapped):
            subs = row['project']['subtitles']
            self.assertTrue(subs['enabled'])
            self.assertIs(subs['style']['two_lines'], True)
            row['status'] = 'Xong'
        batch.share_subtitles(data)
        self.assertTrue(all(r['status'] == 'Xong' for r in data['jobs']))

    def test_share_photo_motion_preserves_each_rows_edits_and_other_presets(self):
        data = self.scan()
        data['jobs'].append(batch.job())
        data['index'] = 1
        first, active, last = data['jobs']
        batch.resolve_subtitles(first)
        first['project']['subtitles']['cues'][0]['text'] = 'Đã chỉnh riêng'
        first['project']['layers'][0].update(scale=145, left=10, top=5, x=42, mirror=True)
        first['project']['layers'][2].update(motion=story_render.DEFAULT_MOTION, speed=3)
        first['project'].update(trim_start=2, volume=45)
        last.update(error='Thiếu ảnh', pending=True)
        for item in data['jobs']:
            item['status'] = 'Xong'
        preset = Motion('Lắc riêng', 2, rotation=((0, 0), (1, 6), (2, 0))).to_dict()
        active['project']['motions'].extend([preset, Motion('Khác', 3).to_dict()])
        controls = dict(motion=preset['name'], speed=1.25, zoom=140, shake=-30)
        active['project']['layers'][0].update(**controls)
        expected = deepcopy(data)
        for i in (0, 2):
            item = expected['jobs'][i]
            item['status'] = ''
            item['project']['layers'][0].update(**controls)
            item['project']['motions'].append(deepcopy(preset))
        batch.share_photo_motion(data)
        self.assertEqual(data, expected)
        first['project']['motions'][-1]['rotation'][1][1] = 9
        self.assertEqual(preset['rotation'][1][1], 6)
        self.assertEqual(last['project']['motions'][-1]['rotation'][1][1], 6)

    def test_share_photo_motion_keeps_conflicting_effect_and_reuses_renamed_preset(self):
        data = self.scan()
        active, other = (row['project'] for row in data['jobs'])
        name = story_render.DEFAULT_MOTION
        active['motions'][0]['rotation'][1][1] = 11
        other['layers'][2]['motion'] = name
        other['motions'].append(Motion(name + ' (2)', 5).to_dict())
        original = deepcopy(other['motions'])
        batch.share_photo_motion(data)
        batch.share_photo_motion(data)
        renamed = name + ' (3)'
        self.assertEqual(other['layers'][0]['motion'], renamed)
        self.assertEqual(other['layers'][2]['motion'], name)
        self.assertEqual(other['motions'], original + [dict(active['motions'][0], name=renamed)])
        batch.validate_session(data)

    def test_share_photo_motion_limit_is_atomic_and_existing_or_empty_motion_still_works(self):
        data = self.scan()
        data['jobs'].append(batch.job())
        active, other, full = (row['project'] for row in data['jobs'])
        for i in range(256 - len(full['motions'])):
            full['motions'].append(Motion(f'Tên {i}', 1).to_dict())
        active['motions'].append(Motion('Mới', 2).to_dict())
        active['layers'][0].update(motion='Mới', speed=.5, zoom=12, shake=22)
        data['jobs'][1]['status'] = 'Xong'
        before = deepcopy(data)
        with self.assertRaisesRegex(ValueError, 'Dòng 3.*256'):
            batch.share_photo_motion(data)
        self.assertEqual(data, before)
        for motion in (story_render.DEFAULT_MOTION, ''):
            active['layers'][0]['motion'] = motion
            batch.share_photo_motion(data)
            for i, project in enumerate((other, full), 1):
                self.assertEqual(project['motions'], before['jobs'][i]['project']['motions'])
                expected = dict(before['jobs'][i]['project']['layers'][0],
                                motion=motion, speed=.5, zoom=12, shake=22)
                self.assertEqual(project['layers'][0], expected)
                self.assertEqual(data['jobs'][i]['status'], '')

    def test_save_restore_loaded_and_pending_jobs(self):
        data = self.scan()
        data['index'] = 1
        batch.resolve_subtitles(data['jobs'][1])
        data['jobs'][1]['project']['subtitles']['cues'][0]['text'] = 'Phiên bản đã sửa'
        file = self.root / 'kể chuyện.json'
        batch.save_session(data, file)
        restored = batch.read_session(file)
        self.assertEqual(data, restored)
        first, second = restored['jobs']
        self.assertTrue(first['pending'])
        self.assertFalse(second['pending'])
        batch.resolve_subtitles(first)
        self.assertEqual(first['project']['subtitles']['cues'][0]['text'], 'Đầu tiên')
        restored['index'] = 99
        with self.assertRaises(ValueError):
            batch.save_session(restored, file)
        self.assertEqual(batch.read_session(file), data)

    def test_bad_rows_stay_blocked_after_sharing_the_valid_layout(self):
        (self.videos / '003.mp4').touch()
        (self.photos / '02.jpg').touch()
        data = self.scan()
        batch.share_layout(data)
        good, duplicate, missing = data['jobs']
        self.assertFalse(batch.problem(good))
        self.assertIn('Trùng ảnh', batch.problem(duplicate))
        self.assertIn('Thiếu ảnh', batch.problem(missing))
        self.assertIn('Thiếu phụ đề', batch.problem(missing))
        (self.subs / '001.srt').rename(self.root / 'moved.srt')
        self.assertIn('Thiếu phụ đề', batch.problem(good))

    def test_unreadable_subtitle_is_retryable(self):
        row = self.scan()['jobs'][0]
        path = Path(row['subtitle'])
        valid = path.read_bytes()
        path.write_bytes(b'invalid')
        with self.assertRaises(ValueError):
            batch.resolve_subtitles(row)
        self.assertTrue(row['pending'])
        self.assertEqual(row['project']['subtitles']['cues'], [])
        path.write_bytes(valid)
        batch.resolve_subtitles(row)
        self.assertFalse(row['pending'])

    def test_unique_names_keep_zero_padding_and_previous_exports(self):
        first, second = self.scan()['jobs']
        for name in ('001_anh.mp4', '001_anh_2.mp4', '001_anh_3.mp4'):
            out = batch.next_output(self.root, first['project'])
            self.assertEqual(out, self.root / name)
            out.write_bytes(b'keep')
        self.assertEqual((self.root / '001_anh.mp4').read_bytes(), b'keep')
        self.assertEqual(batch.next_output(self.root, second['project']).name, '002_anh.mp4')

    @unittest.skipUnless(FFMPEG and FFPROBE, 'Requires ffmpeg and ffprobe on PATH')
    def test_two_numbered_exports_use_their_own_picture_audio_and_cue_time(self):
        for n in (1, 2):
            _ffmpeg('-y', '-f', 'lavfi', '-i', 'color=red:s=320x180:r=25:d=1',
                    '-f', 'lavfi', '-i', f'sine=f={440*n}:r=48000:d=1',
                    '-c:v', 'libx264', '-c:a', 'aac', self.videos / f'{n:03}.mp4')
        Image.new('RGB', (320, 180), (8, 190, 10)).save(self.photos / '1.jpg')
        Image.new('RGB', (320, 180), (8, 10, 190)).save(self.photos / '2.png')
        data = self.scan()
        first = data['jobs'][0]['project']
        first['layers'][0].update(motion='', scale=100)
        first['subtitles']['style'].update(size=120, x=50, y=70)
        first['fps'] = 25
        batch.share_layout(data)
        for n, row in enumerate(data['jobs'], 1):
            self.assertFalse(batch.problem(row))
            batch.resolve_subtitles(row)
            p = row['project']
            out = batch.next_output(self.root, p)
            story_render.run(p, FFMPEG, FFPROBE, threading.Event(), output=out, size=(320, 180))
            self.assertEqual(out.name, f'{n:03}_anh.mp4')
            for t, active in ((.24, 1), (.76, 2)):
                raw = _ffmpeg('-ss', str(t), '-i', out, '-frames:v', '1', '-pix_fmt', 'rgb24',
                              '-f', 'rawvideo', '-')
                frame = Image.frombytes('RGB', (320, 180), raw)
                self.assertGreater(frame.getpixel((20, 20))[n], 160)
                red = frame.crop((70, 100, 250, 155)).getchannel('R')
                self.assertEqual(red.getextrema()[1] > 180, active == n)
            pcm = array.array('h', _ffmpeg('-i', out, '-vn', '-ac', '1', '-ar', '48000',
                                           '-f', 's16le', '-'))[12000:36000]
            crossings = sum(a < 0 <= b for a, b in zip(pcm, pcm[1:]))
            self.assertAlmostEqual(crossings, 220*n, delta=3)


if __name__ == '__main__':
    unittest.main()
