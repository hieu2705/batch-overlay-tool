"""Queue trim regression tests. No GUI, external media or user config required."""
from copy import deepcopy
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import batch_overlay_tool as tool


class QueueColumnsTests(unittest.TestCase):
    def test_cell_edit_uses_effective_opposite_cut(self):
        for mode, field, text, expected in (
                (tool.TRIM_OFF, 'trim_start', '2,25', (2.25, 0)),
                (tool.TRIM_OFF, 'trim_end', '1.1', (0, 1.1)),
                (tool.TRIM_DROP, 'trim_end', '0,25', (5, .25)),
                (tool.TRIM_DROP, 'trim_start', '0', (0, 0)),
                (tool.TRIM_KEEP, 'trim_end', '3.2', (0, 3.2)),
                (tool.TRIM_KEEP, 'trim_start', '0', (0, 0)),
                (tool.TRIM_CUSTOM, 'trim_start', '0', (0, 2.5)),
                (tool.TRIM_CUSTOM, 'trim_end', '.000001', (1.75, .000001))):
            with self.subTest(mode=mode, field=field, text=text):
                p = dict(trim_mode=mode, trim_start=1.75, trim_end=2.5)
                before = dict(p)
                self.assertEqual(tool.edited_trim_pair(p, field, text), expected)
                self.assertEqual(p, before)

    def test_blank_unchanged_and_invalid_edits(self):
        for mode in tool.TRIM_CHOICES:
            self.assertIsNone(tool.edited_trim_pair(dict(trim_mode=mode), 'trim_start', ''))
        self.assertIsNone(tool.edited_trim_pair(dict(trim_mode=tool.TRIM_DROP), 'trim_start', '5,0'))
        self.assertIsNone(tool.edited_trim_pair(dict(trim_mode=tool.TRIM_OFF), 'trim_end', '0'))
        for text in ('-1', '2.2,5', '0.1234567', '.', ',', 'a', '1e4', 'nan', '1000000000'):
            with self.subTest(text=text), self.assertRaises(ValueError):
                tool.edited_trim_pair({}, 'trim_start', text)

    def test_display_active_mode_even_when_custom_fields_have_values(self):
        for mode, expected in ((tool.TRIM_OFF, ('0', '0')),
                               (tool.TRIM_DROP, ('5', '0')),
                               (tool.TRIM_KEEP, ('0', 'Giữ 5s đầu')),
                               (tool.TRIM_CUSTOM, ('3.8', '1.25'))):
            with self.subTest(mode=mode):
                p = dict(trim_mode=mode, trim_start=3.8, trim_end=1.25)
                self.assertEqual(tool.queue_trim_values(p), expected)

    def test_precision_and_missing_values(self):
        self.assertEqual(tool.queue_trim_values({}), ('0', '0'))
        self.assertEqual(tool.queue_trim_values(dict(trim_mode=tool.TRIM_CUSTOM, trim_start=.000001)),
                         ('0.000001', '0'))
        self.assertEqual(tool.queue_trim_values(dict(trim_mode=tool.TRIM_CUSTOM, trim_end=12.345678)),
                         ('0', '12.345678'))


class ApplyQueueTrimTests(unittest.TestCase):
    def setUp(self):
        # All three sources have the same basename. The third left the queue earlier.
        self.folders = ['Dự án A/nguồn', 'Dự án B/nguồn']
        self.archived = 'Dự án cũ/nguồn'
        self.profiles = {}
        modes = (tool.TRIM_OFF, tool.TRIM_KEEP, tool.TRIM_DROP)
        for i, folder in enumerate(self.folders + [self.archived]):
            self.profiles[tool.folder_identity(folder)] = tool.visual_settings(dict(
                trim_mode=modes[i], trim_start=7 + i, trim_end=4 + i,
                out_dir=f'output/{i}', bg_dir=f'backgrounds/{i}', fx_dir=f'effects/{i}',
                fx_selected=f'{i}.mp4', fx_random=False, fx2_enabled=i == 1,
                fx2_path=f'layer/{i}.mov', src_scale=80 + i, canvas=tool.CANVAS_CHOICES[i],
            ))

    def test_only_trim_fields_change_in_queued_profiles(self):
        before = deepcopy(self.profiles)
        folders = list(self.folders)
        updated = tool.with_queue_trim(self.profiles, folders, 1.25, 2.075)
        self.assertIsNot(updated, self.profiles)
        self.assertEqual(self.profiles, before)
        self.assertEqual(folders, self.folders)
        expected = deepcopy(before)
        for folder in self.folders:
            expected[tool.folder_identity(folder)].update(
                trim_mode=tool.TRIM_CUSTOM, trim_start=1.25, trim_end=2.075)
        self.assertEqual(updated, expected)
        self.assertEqual(tool.with_queue_trim(updated, folders, 1.25, 2.075), expected)

    def test_noncontiguous_selection_does_not_update_other_queued_sources(self):
        queue = [f'project_{i}/nguồn' for i in range(6)]
        profiles = {tool.folder_identity(folder): tool.visual_settings(dict(
            trim_mode=tool.TRIM_CUSTOM, trim_start=i, trim_end=i / 2,
            out_dir=f'output/{i}', bg_dir=f'bg/{i}', fx_dir=f'fx/{i}'))
                    for i, folder in enumerate(queue)}
        expected = deepcopy(profiles)
        selected = [queue[i] for i in (5, 0, 3)]
        for folder in selected:
            expected[tool.folder_identity(folder)].update(trim_start=2.5, trim_end=.25)
        actual = tool.with_queue_trim(profiles, selected, 2.5, .25)
        self.assertEqual(actual, expected)
        self.assertEqual(tool.migrate_folder_profiles(dict(queue=queue, folder_settings=actual)), expected)
        self.assertEqual(profiles[tool.folder_identity(queue[5])]['trim_start'], 5)

    def test_reapply_to_smaller_queue_uses_normalized_paths(self):
        first = tool.with_queue_trim(self.profiles, self.folders, 1, 2)
        changed = tool.with_queue_trim(first, ['Dự án A/./nguồn/'], 0, 3.5)
        a, b = map(tool.folder_identity, self.folders)
        self.assertEqual(set(changed), set(first))
        self.assertEqual(changed[a], dict(first[a], trim_start=0, trim_end=3.5))
        self.assertEqual(changed[b], first[b])
        self.assertEqual(first[a]['trim_start'], 1)
        self.assertEqual(first[a]['trim_end'], 2)

    def test_zero_and_one_sided_cuts_reach_render_settings(self):
        for start, end in ((0, 0), (0, 1.125), (3.75, 0), (0.000001, 0.75)):
            with self.subTest(start=start, end=end):
                profiles = tool.with_queue_trim(self.profiles, self.folders, start, end)
                params = dict(tool.DEFAULTS, trim_mode=tool.TRIM_KEEP, _folder_profiles=profiles)
                for folder in self.folders:
                    actual = tool.folder_params(params, folder)
                    self.assertEqual(actual['trim_mode'], tool.TRIM_CUSTOM)
                    self.assertEqual(tool.clip_range(actual, {'dur': 10}),
                                     (start, round(10 - start - end, 6)))

    def test_empty_queue_keeps_all_profiles(self):
        expected = deepcopy(self.profiles)
        self.assertEqual(tool.with_queue_trim(self.profiles, [], 1, 2), expected)
        self.assertEqual(self.profiles, expected)

    def test_new_and_legacy_sources_get_independent_profiles(self):
        first, second = map(tool.folder_identity, self.folders)
        legacy = {first: {'bg_dir': 'old-bg', 'out_dir': 'old-output'}}
        updated = tool.with_queue_trim(legacy, self.folders, 1.25, 0.75)
        for key in (first, second):
            self.assertEqual(updated[key]['trim_mode'], tool.TRIM_CUSTOM)
            self.assertEqual(updated[key]['trim_start'], 1.25)
            self.assertEqual(updated[key]['trim_end'], 0.75)
        updated[first]['trim_start'] = 4
        self.assertEqual(updated[second]['trim_start'], 1.25)
        self.assertEqual(legacy, {first: {'bg_dir': 'old-bg', 'out_dir': 'old-output'}})
        self.assertEqual(updated[first]['out_dir'], 'old-output')
        self.assertNotEqual(updated[second].get('out_dir'), 'old-output')

    def test_invalid_seconds_leave_profiles_untouched(self):
        before = deepcopy(self.profiles)
        for bad in (-1, True, None, '1.5', float('nan'), float('inf'), 1_000_000_000):
            for pair in ((bad, 2), (1, bad)):
                with self.subTest(pair=pair):
                    with self.assertRaises(ValueError):
                        tool.with_queue_trim(self.profiles, self.folders, *pair)
                    self.assertEqual(self.profiles, before)

    def test_config_round_trip_preserves_full_profiles_and_order(self):
        updated = tool.with_queue_trim(self.profiles, self.folders, 2.5, 0.125)
        config = dict(tool.DEFAULTS, queue=self.folders, folder_settings=updated)
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(tool, 'CONFIG_PATH', str(Path(tmp) / 'test_config.json')):
                self.assertTrue(tool.save_config(config))
                loaded = tool.load_config()
        self.assertEqual(loaded['queue'], self.folders)
        self.assertEqual(tool.migrate_folder_profiles(loaded), updated)
        self.assertEqual(loaded['trim_mode'], tool.TRIM_OFF)
        self.assertEqual(loaded['folder_settings'][tool.folder_identity(self.archived)],
                         self.profiles[tool.folder_identity(self.archived)])


if __name__ == '__main__':
    unittest.main()
