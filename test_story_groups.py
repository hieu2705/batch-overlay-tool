"""Exercise folder queues without writing to any real source or export folder."""
from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest

import story_batch as batch
import story_groups as groups
import story_render as engine
from story_queue import plan_queue


class StoryGroupTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve() / 'Bộ thư mục'
        self.queue = self.base / 'queue.json'
        self.project = engine.default_project()

    def make(self, name, *, video='nguon', image='anh', subtitle=None):
        root = self.base / name
        v, i, s = root/video, root/image, root/(subtitle or video)
        for d in {v, i, s}:
            d.mkdir(parents=True)
        for n in [2, 1]:
            stem = f'{n:03} - Tập 42'
            (v/f'{stem}.mp4').touch()
            (i/f'{n}.jpg').touch()
            (s/f'{stem}.pt.srt').write_text('1\n00:00:00,000 --> 00:00:01,000\nCâu một\n',
                                             encoding='utf-8')
        return root

    def test_discover_one_level_natural_order_and_no_exports(self):
        t10 = self.make('T10')
        t2 = self.make('T2', video='NGUỒN', image='ẢNH')
        self.make('clip')
        self.make('nested/T3')
        (self.base/'T4'/'nguon').mkdir(parents=True)
        self.assertEqual(groups.discover(self.base), [t2, t10])
        self.assertEqual(groups.discover(t2), [t2])
        self.assertEqual(groups.folders_for(t2), [str(t2/x) for x in ('NGUỒN', 'ẢNH', 'NGUỒN')])
        self.assertEqual(groups.output_for(t2), t2/'clip')
        with self.assertRaisesRegex(ValueError, 'ảnh'):
            groups.folders_for(self.base/'T4')

    def test_standalone_subs_ambiguous_and_without_subs(self):
        for name in ('Phụ đề', 'srt', 'sub'):
            root = self.make(name, subtitle=name)
            self.assertEqual(groups.folders_for(root)[2], str(root/name))
            self.assertEqual(groups.folders_for(root, False)[2], '')
            self.assertTrue(groups.build_group(root, self.project)['data']['jobs'][0]['pending'])
        (root/'Phụ đề').mkdir()
        with self.assertRaisesRegex(ValueError, 'nhiều thư mục'):
            groups.folders_for(root)
        item = groups.build_group(root, self.project, False)['data']['jobs'][0]
        self.assertFalse(item['pending'] or item['subtitle'] or item['error'])
        self.assertFalse(item['project']['subtitles']['enabled'])
        (root/'ảnh').mkdir()
        with self.assertRaisesRegex(ValueError, 'nhiều thư mục'):
            groups.folders_for(root, False)

    def test_build_uses_current_layout_but_new_media_and_own_output(self):
        self.project.update(source='example.mp4', output_dir='other', trim_end=7)
        self.project['layers'][2].update(path='effect.mp4', opacity=77)
        self.project['subtitles']['cues'] = [dict(start=0, end=1, text='Câu cũ')]
        root = self.make('T18')
        group = groups.build_group(root, self.project)
        self.assertEqual(group['name'], 'T18')
        self.assertEqual(group['output'], str(root/'clip'))
        self.assertFalse((root/'clip').exists())
        first, last = group['data']['jobs']
        self.assertEqual([first['number'], last['number']], [1, 2])
        for n, item in enumerate((first, last), 1):
            p = item['project']
            self.assertEqual(Path(p['source']).parent, root/'nguon')
            self.assertEqual(p['layers'][0]['path'], str(root/'anh'/f'{n}.jpg'))
            self.assertEqual(item['subtitle'], str(root/'nguon'/f'{n:03} - Tập 42.pt.srt'))
            self.assertEqual(p['subtitles']['cues'], [])
            self.assertTrue(item['pending'])
            self.assertEqual(p['layers'][2]['opacity'], 77)
            self.assertEqual(p['trim_end'], 7)
            self.assertEqual(p['output_dir'], group['output'])
        first['project']['layers'][2]['opacity'] = 10
        self.assertEqual(last['project']['layers'][2]['opacity'], 77)
        self.assertEqual(self.project['layers'][2]['opacity'], 77)
        self.assertEqual(self.project['output_dir'], 'other')

    def test_pairing_errors_are_per_video_and_first_valid_is_active(self):
        root = self.make('T19')
        (root/'anh'/'1.jpg').unlink()
        (root/'nguon'/'001 - Tập 42.pt.srt').unlink()
        data = groups.build_group(root, self.project)['data']
        self.assertEqual(data['index'], 1)
        self.assertIn('Thiếu ảnh', data['jobs'][0]['error'])
        self.assertIn('Thiếu phụ đề', data['jobs'][0]['error'])
        self.assertEqual(data['jobs'][1]['error'], '')
        for folder in ('anh', 'nguon'):
            (self.base/'T20'/folder).mkdir(parents=True)
        with self.assertRaisesRegex(ValueError, 'chưa có video'):
            groups.build_group(self.base/'T20', self.project)

    def test_capture_preserves_manual_edits_and_drops_previous_results(self):
        root = self.make('T18')
        old = groups.build_group(root, self.project)
        data = old['data']
        first, second = data['jobs']
        first.update(status='Xong', queue_file='1_anh.mp4')
        batch.resolve_subtitles(first)
        first['project']['subtitles']['cues'][0]['text'] = 'Câu đã sửa'
        second['project']['trim_start'] = 8
        data['folders'] = ['', '', '']
        before = deepcopy(data)
        new = groups.capture(data, self.base/'Riêng')
        self.assertEqual(data, before)
        self.assertEqual(groups.key(new), root/'nguon')
        self.assertEqual(new['name'], 'T18')
        one, two = new['data']['jobs']
        self.assertEqual(one['status'], '')
        self.assertNotIn('queue_file', one)
        self.assertEqual(one['project']['subtitles']['cues'][0]['text'], 'Câu đã sửa')
        self.assertEqual(two['project']['trim_start'], 8)
        self.assertTrue(two['pending'])
        one['project']['subtitles']['cues'][0]['text'] = 'Thay đổi'
        self.assertEqual(data, before)
        with self.assertRaisesRegex(ValueError, 'đã có'):
            groups.validate_queue([old, new])
        data['jobs'][0]['project']['source'] = str(self.base/'Tệp lẻ'/'001.mp4')
        self.assertEqual(groups.capture(data, self.base/'Xuất')['name'], 'Tệp lẻ')

    def test_output_guards_and_atomic_change(self):
        root = self.make('T18')
        group = groups.build_group(root, self.project)
        group['data']['jobs'][0].update(status='Xong', queue_file='x.mp4')
        other = self.make('T19')
        group['data']['jobs'][1]['project']['source'] = str(other/'nguon'/'2.mp4')
        expected = deepcopy(group)
        for bad in ('  ', None, root/'nguon', root/'anh'/'1.jpg', other/'nguon'):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                groups.set_output(group, bad)
            self.assertEqual(group, expected)
        groups.set_output(group, self.base/'Xuất riêng')
        self.assertTrue(all(j['project']['output_dir'] == str(self.base/'Xuất riêng')
                            for j in group['data']['jobs']))
        self.assertEqual(group['data']['jobs'][0]['queue_file'], 'x.mp4')
        with self.assertRaisesRegex(ValueError, 'video nguồn'):
            groups.capture(batch.session(), self.base/'Xuất')
        second = groups.build_group(other, self.project)
        groups.set_output(second, root/'nguon')
        with self.assertRaisesRegex(ValueError, 'trùng'):
            groups.validate_queue([group, second])

    def test_persistence_offline_and_invalid_save_preserves_previous_file(self):
        self.assertEqual(groups.read_queue(self.queue), [])
        first, second = [groups.build_group(self.make(n), self.project) for n in ('T19', 'T18')]
        item = first['data']['jobs'][0]
        item.update(status='Xong • 2.0×', queue_file='001 - Tập 42_anh.mp4')
        groups.save_queue([first, second], self.queue)
        before = self.queue.read_bytes()
        (self.base/'T19').rename(self.base/'Ngoại tuyến')
        self.assertEqual(groups.read_queue(self.queue), [first, second])
        for bad in ('../bad.mp4', r'..\bad.mp4', r'C:\bad.mp4', 'dir/s.mp4', '..', 3, None):
            item['queue_file'] = bad
            with self.subTest(name=bad), self.assertRaises(ValueError):
                groups.save_queue([first], self.queue)
            self.assertEqual(self.queue.read_bytes(), before)
        groups.save_queue([], self.queue)
        self.assertEqual(groups.read_queue(self.queue), [])

    def test_bad_files_are_not_replaced(self):
        group = groups.build_group(self.make('T18'), self.project)
        group['data']['index'] = 42
        for bad in ('{', '[]', '{}', json.dumps(dict(format='story-groups-1', groups=[group])),
                    '{"format":"story-groups-1","groups":[{}]}'):
            self.queue.write_text(bad, encoding='utf-8')
            with self.subTest(bad=bad[:30]), self.assertRaises(ValueError):
                groups.read_queue(self.queue)
            self.assertEqual(self.queue.read_text(encoding='utf-8'), bad)

    def test_repair_missing_partners_without_resetting_completed_rows(self):
        root = self.make('T18')
        caption = root/'nguon'/'002 - Tập 42.pt.srt'
        photo = root/'anh'/'2.jpg'
        caption.unlink()
        photo.unlink()
        g = groups.build_group(root, self.project)
        done, missing = g['data']['jobs']
        done.update(status='Xong', queue_file='001.mp4')
        before = deepcopy(done)
        missing['project']['volume'] = 85
        self.assertTrue(batch.problem(missing))
        caption.touch()
        self.assertFalse(groups.repair_missing(g))
        photo.touch()
        self.assertEqual(groups.repair_missing(g), 1)
        self.assertEqual(batch.problem(missing), '')
        self.assertTrue(missing['pending'])
        self.assertEqual(missing['project']['volume'], 85)
        self.assertEqual(missing['subtitle'], str(caption))
        self.assertEqual(done, before)

    def test_order_snapshot_skip_only_real_successes_and_keep_other_sets_out(self):
        queue = [groups.build_group(self.make(n), self.project) for n in ('T20', 'T18', 'T19')]
        a, b = queue[0]['data']['jobs']
        a.update(status='Xong • 1s', queue_file='done.mp4')
        b.update(status='Xong • 2s', queue_file='removed.mp4')
        out = Path(queue[0]['output'])
        out.mkdir()
        (out/'done.mp4').touch()
        queue[2]['data']['jobs'][0]['error'] = 'Thiếu ảnh'
        plan, rejected = plan_queue(queue, (2, 0), True)
        self.assertEqual([(i, [n for n, _ in jobs]) for i, _, jobs in plan], [(0, [1]), (2, [1])])
        self.assertEqual(len(rejected), 1)
        self.assertIn('T19', rejected[0])
        self.assertEqual(plan[0][1], out)
        b['project']['volume'] = 0
        self.assertEqual(plan[0][2][0][1]['project']['volume'], 100)
        self.assertEqual(len(plan_queue(queue, [0], False)[0][0][2]), 2)
        a['status'] = 'Lỗi • tệp khác'
        self.assertEqual(len(plan_queue(queue, [0], True)[0][0][2]), 2)


if __name__ == '__main__':
    unittest.main()
