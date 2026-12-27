"""Exercise the story queue without Tk windows, subprocesses or a GPU."""
from pathlib import Path
from queue import SimpleQueue
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import story_batch as batch
import story_ui as ui


class StoryParallelTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.memory = SimpleNamespace(available=32 * 1024**3)
        self.enterContext(patch.object(ui.psutil, 'virtual_memory', return_value=self.memory))
        self.cpus = self.enterContext(patch.object(ui.os, 'cpu_count', return_value=16))
        self.enterContext(patch.object(ui.engine, 'probe', return_value={'dur': 12}))
        self.opened = self.enterContext(patch.object(ui.os, 'startfile', create=True))
        self.alert = self.enterContext(patch.object(ui.messagebox, 'showerror'))
        self.posts = SimpleQueue()
        self.values, self.labels = [], []
        self.ed = ed = ui.StoryEditor.__new__(ui.StoryEditor)
        ed.app = SimpleNamespace(post=self.posts.put, log=Mock())
        ed.stop = threading.Event()
        ed.ffmpeg, ed.ffprobe = 'fake', 'fake'
        ed.encoder_args = lambda codec, quality: codec
        ed._busy, ed.persist, ed.status = Mock(), Mock(), Mock()
        ed.preview = SimpleNamespace(refresh=Mock())
        ed._row, ed._count = Mock(), Mock()
        ed._finished = Mock(wraps=ed._finished)
        ed.progress = {}

        def label(text):
            self.values.append(ed.progress['value'])
            self.labels.append(text)

        ed.lbl = SimpleNamespace(config=label)
        ed.data = batch.session()
        ed.data['jobs'] = [batch.job() for _ in range(8)]
        for i, item in enumerate(ed.data['jobs']):
            item['project'].update(source=f'{i}/clip.mp4', size='1280x720')
        self.plans = {'auto': 'nvenc'}

    def jobs(self, rows):
        return [(i, self.ed.data['jobs'][i]) for i in rows]

    def run_queue(self, rows, render, *, limit=2, trial=False, start=0):
        ed = self.ed
        ed.parallel_limit = limit
        jobs = self.jobs(rows)
        for _, item in jobs:
            item['status'] = 'Chờ'
        with patch.object(ui.engine, 'run', side_effect=render) as run:
            ed._worker(jobs, self.folder, self.plans, trial, start)
        # Deliberately drain the UI queue only after the worker returns. This
        # also catches late binding of job identifiers and status messages.
        ed._row.assert_not_called()
        ed._finished.assert_not_called()
        self.assertEqual(ed.progress, {})
        while not self.posts.empty():
            self.posts.get_nowait()()
        ed._finished.assert_called_once()
        ed._busy.assert_called_once_with(False)
        self.assertEqual(self.values, sorted(self.values))
        self.assertTrue(all(0 <= value <= 100 for value in self.values))
        return run, ed._finished.call_args.args, [row['status'] for _, row in jobs]

    def test_workers_respect_budget_trial_and_encoder(self):
        jobs = self.jobs(range(5))
        cap = self.ed._export_workers
        self.assertEqual(cap(jobs, self.plans, False), 1)
        self.ed.parallel_limit = 3
        self.assertEqual(cap(jobs, self.plans, False), 3)
        self.assertEqual(cap(jobs[:2], self.plans, False), 2)
        self.assertEqual(cap(jobs, self.plans, True), 1)
        for other in ('cpu', 'qsv', 'amf'):
            self.assertEqual(cap(jobs, dict(self.plans, other=other), False), 1)
        self.cpus.return_value = 8
        self.assertEqual(cap(jobs, self.plans, False), 2)
        self.cpus.return_value = None
        self.assertEqual(cap(jobs, self.plans, False), 1)
        self.cpus.return_value = 16
        self.memory.available = 10 * 1024**3
        jobs[0][1]['project']['size'] = '720x1280'
        self.assertEqual(cap(jobs, self.plans, False), 2)
        jobs[1][1]['project']['size'] = '1080x1920'
        self.assertEqual(cap(jobs, self.plans, False), 1)
        self.memory.available = 14 * 1024**3
        self.assertEqual(cap(jobs, self.plans, False), 2)
        with patch.object(ui.psutil, 'virtual_memory', side_effect=OSError()):
            self.assertEqual(cap(jobs, self.plans, False), 1)

    def test_parallel_progress_and_duplicate_output_names(self):
        old = self.folder / 'clip_anh.mp4'
        old.write_bytes(b'keep')
        barrier = threading.Barrier(2, timeout=3)

        def render(p, *args, output, progress, report, **kwargs):
            barrier.wait()
            progress(.25 if p['source'].startswith('2/') else .75)
            barrier.wait()
            progress(1.)
            report(output.name)
            return output

        run, summary, statuses = self.run_queue([2, 6], render)
        self.assertEqual(run.call_count, 2)
        self.assertEqual(old.read_bytes(), b'keep')
        self.assertTrue(statuses[0].endswith('NVENC • clip_anh_2.mp4'), statuses)
        self.assertTrue(statuses[1].endswith('NVENC • clip_anh_3.mp4'), statuses)
        self.assertIn(50., self.values)
        self.assertEqual(self.values[-1], 100.)
        self.assertIn('2/2 xong', self.labels[-1])
        self.assertIn('fps', self.labels[-1])
        self.assertEqual(summary[:4], (2, 2, [], None))
        self.assertGreater(summary[4], 0)
        self.assertEqual(summary[5], 24)
        self.assertIn('×', self.ed.status.call_args.args[0])
        self.ed.app.log.assert_any_call('clip_anh_2.mp4')
        self.opened.assert_not_called()

    def test_cancel_stops_running_and_never_launches_waiting_rows(self):
        barrier = threading.Barrier(2, action=self.ed.stop.set, timeout=3)

        def render(p, ffmpeg, ffprobe, cancel, *, progress, **kwargs):
            progress(.5)
            barrier.wait()
            if cancel.is_set():
                raise ui.engine.Cancelled()

        run, summary, statuses = self.run_queue([1, 3, 4, 5, 7], render)
        self.assertEqual(run.call_count, 2)
        self.assertEqual(statuses, ['Đã dừng', 'Đã dừng', '', '', ''])
        self.assertEqual(summary[:4], (0, 5, [], None))
        self.assertEqual(summary[5], 0)
        self.assertEqual(self.values[-1], 20)
        self.assertIn('Đã dừng', self.ed.status.call_args.args[0])
        self.alert.assert_not_called()

    def test_three_workers_drain_two_groups_with_fractional_progress(self):
        barrier = threading.Barrier(3, timeout=3)

        def render(p, *args, output, progress, **kwargs):
            barrier.wait()
            for n in range(1, 101):
                progress(n / 100)
            return output

        run, summary, statuses = self.run_queue(range(6), render, limit=3)
        self.assertEqual(len({call.kwargs['output'] for call in run.call_args_list}), 6)
        self.assertTrue(all(status.startswith('Xong') for status in statuses))
        self.assertEqual(self.values[-1], 100)
        self.assertEqual(summary[:4], (6, 6, [], None))
        self.assertEqual(summary[5], 72)

    def test_unavailable_pool_falls_back_to_serial(self):
        with patch.object(ui, 'ThreadPoolExecutor', side_effect=RuntimeError('No threads')):
            run, summary, _ = self.run_queue([0, 1], lambda *args, output, **kwargs: output)
        self.assertEqual(run.call_count, 2)
        self.assertEqual(summary[:4], (2, 2, [], None))

    def test_failed_encoder_retries_same_path_without_double_counting_progress(self):
        def render(p, *args, codec, output, progress, **kwargs):
            if codec == 'nvenc':
                progress(.6)
                raise RuntimeError('NVENC busy')
            progress(.2)
            progress(.9)
            return output

        run, summary, statuses = self.run_queue([3], render)
        calls = [call.kwargs for call in run.call_args_list]
        self.assertEqual([call['codec'] for call in calls], ['nvenc', 'cpu'])
        self.assertEqual(calls[0]['output'], calls[1]['output'])
        self.assertIn('CPU • clip_anh.mp4', statuses[0])
        self.assertIn(60, self.values)
        self.assertEqual(self.values[-1], 100)
        self.assertEqual((summary[0], summary[2], summary[5]), (1, [], 12))

    def test_error_isolated_and_queue_continues(self):
        def render(p, *args, output, **kwargs):
            if p['source'].startswith('1/'):
                raise ValueError('Sai dữ liệu')
            return output

        run, summary, statuses = self.run_queue([0, 1, 4, 5], render)
        self.assertEqual(run.call_count, 4)
        self.assertEqual(statuses[1], 'Lỗi • Sai dữ liệu')
        self.assertEqual(sum(s.startswith('Xong') for s in statuses), 3)
        self.assertEqual(summary[:4], (3, 4, ['clip.mp4 • Sai dữ liệu'], None))
        self.assertEqual(summary[5], 36)
        self.alert.assert_called_once()

    def test_trial_seeks_and_opens_only_the_preview(self):
        def render(p, *args, output, **kwargs):
            return output

        run, summary, statuses = self.run_queue([5], render, limit=3, trial=True, start=7)
        trial = self.folder / 'Xem thu' / 'clip_anh.mp4'
        self.assertEqual(summary[:4], (1, 1, [], trial))
        self.assertEqual(summary[5], 5)
        self.assertTrue(statuses[0].startswith('Bản thử'))
        self.assertEqual(run.call_args.kwargs['at'], 7)
        self.assertEqual(run.call_args.kwargs['seconds'], 10)
        self.opened.assert_called_once_with(str(trial))


if __name__ == '__main__':
    unittest.main()
