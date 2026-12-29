"""Exercise the real autosaves in an isolated folder and guard normal exit vs. update."""
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import batch_overlay_tool as tool
import story_batch as batch
import story_groups as groups
from premiere_motion import Motion


class ResetTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = root = Path(temp.name)
        self.config = root / 'batch_overlay_tool_config.json'
        self.story = root / 'batch_overlay_story.json'
        self.queue = root / 'batch_overlay_story_queue.json'
        self.backup = root / 'Phien-truoc'
        swap = patch.object(tool, 'CONFIG_PATH', str(self.config))
        swap.start()
        self.addCleanup(swap.stop)
        self.assertTrue(tool.save_config(dict(tool.DEFAULTS, queue=[str(root)], theme='light',
                                              folder_settings={'saved': {'trim_start': 6}})))
        self.fx = Motion('Chuyển động đã nhập', 2, rotation=((0, 0), (2, 1))).to_dict()
        data = batch.session([self.fx])
        data['folders'][0] = str(root / 'nguon')
        item = data['jobs'][0]['project']
        item.update(source=str(root / 'nguon' / '001.mp4'), volume=23)
        item['layers'][0].update(motion=self.fx['name'])
        item['subtitles']['style'].update(font='Arial', two_lines=False)
        batch.save_session(data, self.story)
        groups.save_queue([groups.capture(data, root / 'clip')], self.queue)

    def test_reset_preserves_explicit_files_and_a_reopenable_copy(self):
        files = ['batch_overlay_tool_presets.json', 'batch_overlay_story_recovered.json',
                 'batch_overlay_story_queue_recovered.json', 'T18.story.json', '001.mp4', '1.jpg']
        for name in files:
            (self.folder / name).write_bytes(b'unchanged')
        previous = batch.read_session(self.story)
        queue = groups.read_queue(self.queue)
        tool.reset_on_exit(self.folder, self.config)
        self.assertEqual(tool.load_config(), tool.default_config())
        self.assertEqual(groups.read_queue(self.queue), [])
        data = batch.read_session(self.story)
        self.assertEqual(data, batch.session([self.fx]))
        self.assertEqual(data['jobs'][0]['project']['subtitles']['style']['font'], 'Calibri')
        # A second idle reset must not replace the useful backup with defaults.
        tool.reset_on_exit(self.folder, self.config)
        self.assertEqual(batch.read_session(self.backup / 'Lam-anh.story.json'), previous)
        self.assertEqual(groups.read_queue(self.backup / self.queue.name), queue)
        self.assertEqual(json.loads((self.backup / self.config.name).read_text('utf8'))['theme'], 'light')
        for name in files:
            self.assertEqual((self.folder / name).read_bytes(), b'unchanged')

    def test_failed_last_write_restores_both_modes(self):
        before = {path: path.read_bytes() for path in (self.config, self.story, self.queue)}
        replace = os.replace

        def locked(source, dest):
            if Path(dest) == self.queue:
                raise PermissionError('file in use')
            return replace(source, dest)

        with patch.object(os, 'replace', side_effect=locked), self.assertRaises(PermissionError):
            tool.reset_on_exit(self.folder, self.config)
        self.assertEqual({p: p.read_bytes() for p in before}, before)

    def test_corrupt_autosave_is_kept_for_recovery(self):
        self.story.write_bytes(b'broken')
        tool.reset_on_exit(self.folder, self.config)
        self.assertEqual((self.backup / 'Lam-anh.story.json').read_bytes(), b'broken')
        self.assertEqual(batch.read_session(self.story), batch.session())

    @unittest.skipIf(tool.tk is None, 'No Tkinter')
    def test_update_restart_keeps_working_session(self):
        window = Mock(rendering=False, story=None)
        with patch.object(tool.updater, 'activate') as activate, patch.object(tool, 'reset_on_exit') as reset:
            tool.App.activate_update(window, 'new.exe')
            activate.assert_called_once_with(tool.APP_DIR, 'new.exe')
            window._save_workspace.assert_called_once()
            window._shutdown.assert_called_once()
            window.on_close.assert_not_called()
            reset.assert_not_called()

    @unittest.skipIf(tool.tk is None, 'No Tkinter')
    def test_cancel_on_save_failure_keeps_window_and_files(self):
        window = Mock(rendering=False, story=None, update_busy=False)
        window._save_workspace.side_effect = RuntimeError('save failed')
        with patch.object(tool.messagebox, 'askyesno', return_value=False), patch.object(tool, 'reset_on_exit') as reset:
            tool.App.on_close(window)
            window._shutdown.assert_not_called()
            reset.assert_not_called()
