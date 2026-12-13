"""Check the queue handed to the worker without opening Tk or touching user data."""
import unittest
from unittest.mock import Mock, call, patch

import batch_overlay_tool as tool


@unittest.skipIf(tool.tk is None, 'Tkinter is unavailable')
class RenderSelectionTests(unittest.TestCase):
    def setUp(self):
        self.folders = ['A/nguồn', 'B/nguồn', 'C/nguồn']
        self.profiles = {
            tool.folder_identity(f): dict(bg_dir=f'bg{i}', fx_dir=f'fx{i}', out_dir=f'out{i}',
                                          trim_mode=tool.TRIM_CUSTOM, trim_start=i, trim_end=.5)
            for i, f in enumerate(self.folders)
        }
        self.app = Mock(queue=list(self.folders), rendering=False, enc_detecting=False, update_busy=False,
                        folder_settings=self.profiles, cfg=dict(folder_settings=self.profiles),
                        bg_files=[], fx_files=[], timers={}, gen={'fx': 0}, pbar={})
        self.app.get_params.side_effect = lambda: dict(tool.DEFAULTS)
        self.app.selected_indices.return_value = [2, 0]
        for obj, key, value in (
                (tool, 'FFMPEG', 'ffmpeg'), (tool, 'messagebox', Mock()),
                (tool, 'save_config', Mock()), (tool.threading, 'Thread', Mock()),
                (tool, 'list_videos', Mock(return_value=['video.mp4'])),
                (tool, 'render_plan', Mock(return_value=dict(
                    workers=1, cpus=2, available_gb=4, filter_threads=1)))):
            override = patch.object(obj, key, value)
            override.start()
            self.addCleanup(override.stop)

    def test_reverse_selection_snapshots_only_selected_folders_in_queue_order(self):
        tool.list_videos.side_effect = lambda path: [] if path == 'bg1' else ['video.mp4']
        tool.App.start_render(self.app, selected_only=True)
        tool.threading.Thread.return_value.start.assert_called_once()
        params, folders = tool.threading.Thread.call_args.kwargs['args'][:2]
        self.assertEqual(folders, self.folders[::2])
        self.assertEqual(self.app.set_qstatus.call_args_list, [call(f, 'Chờ') for f in folders])
        saved = tool.save_config.call_args.args[0]
        self.assertEqual(saved['queue'], self.folders)
        self.assertEqual(saved['folder_settings'], self.profiles)
        self.assertNotIn('_selected_only', saved)
        self.app.selected_indices.return_value.clear()
        self.profiles[tool.folder_identity(folders[1])]['trim_start'] = 9
        self.assertEqual([tool.folder_params(params, f)['trim_start'] for f in folders], [0, 2])

    def test_empty_selection_never_falls_back_to_whole_queue(self):
        self.app.selected_indices.return_value = []
        tool.App.start_render(self.app, selected_only=True)
        tool.threading.Thread.assert_not_called()
        self.app.set_qstatus.assert_not_called()
        tool.list_videos.assert_not_called()

    def test_unselected_source_is_still_protected(self):
        self.profiles[tool.folder_identity(self.folders[0])]['out_dir'] = self.folders[1]
        tool.App.start_render(self.app, selected_only=True)
        tool.messagebox.showerror.assert_called_once()
        tool.threading.Thread.assert_not_called()

    def test_default_action_still_renders_every_folder(self):
        tool.App.start_render(self.app)
        self.assertEqual(tool.threading.Thread.call_args.kwargs['args'][1], self.folders)
        self.app.selected_indices.assert_not_called()


if __name__ == '__main__':
    unittest.main()
