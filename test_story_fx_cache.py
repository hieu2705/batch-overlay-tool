"""Shared FX are local to one export. Verify eligibility, fallback, cleanup and frames."""
import copy
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import story_batch
import story_effects
import story_fx_cache as cache
import story_render as engine


class QueueCacheTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.fx = self.folder/'Tuyết.mp4'
        self.fx.write_bytes(b'test-file')
        p = engine.default_project()
        p.update(source='source.mp4', fps=30)
        p['layers'][0]['path'] = '1.jpg'
        story_effects.set_effect(p, self.fx)
        self.jobs = [(i, story_batch.job(copy.deepcopy(p))) for i in (4, 7, 9)]
        self.project = self.jobs[0][1]['project']
        self.plans = {'auto': 'nvenc'}
        self.stop = threading.Event()
        self.log = Mock()

        self.stream = dict(duration='300', start_time='0', nb_frames='18000',
                           avg_frame_rate='60/1', r_frame_rate='60/1')
        self.photo = dict(color_range='pc', color_space='bt470bg')
        self.duration = 3100

        def probe(_, path):
            if Path(path) == self.fx:
                return dict(video=self.stream, w=1280, h=720, dur=300.001995)
            if path.endswith('.jpg'):
                return dict(video=self.photo)
            return dict(dur=self.duration)
        self.enterContext(patch.object(engine, 'probe', side_effect=probe))
        self.enterContext(patch.object(cache.accel, 'binary_for', return_value='gpu.exe'))
        self.space = self.enterContext(patch.object(cache.shutil, 'disk_usage',
                                      return_value=SimpleNamespace(free=50*1024**3)))

    def shared(self):
        return cache.shared_effect(self.jobs, self.plans, 'ffmpeg', 'ffprobe', self.folder,
                                   self.stop, self.log, Mock())

    @staticmethod
    def create(_, folder, key, *args):
        path = folder/'effect.nut'
        path.write_bytes(b'ready')
        return path

    def test_share_once_only_for_compatible_jobs_then_remove(self):
        self.jobs[1][1]['project']['layers'][-1]['tolerance'] = 40
        before = copy.deepcopy(self.jobs)
        with patch.object(cache, '_encode', side_effect=self.create) as build:
            with self.shared() as entries:
                self.assertEqual(set(entries), {4, 9})
                item = entries[4]
                self.assertEqual(item.path, entries[9].path)
                self.assertTrue(item.path.is_file())
                self.assertTrue(item.matches(self.project['layers'][-1], (1280, 720), 30))
                self.assertFalse(item.matches(self.project['layers'][-1], (1280, 720), 60))
                self.fx.write_bytes(b'source changed')
                self.assertFalse(item.matches(self.project['layers'][-1], (1280, 720), 30))
            self.assertFalse(item.path.parent.exists())
            build.assert_called_once()
        self.assertEqual(self.jobs, before)

    def test_incompatible_jobs_do_not_use_this_color_or_timing_path(self):
        p = self.project
        for change in (dict(key=''), dict(key='#000000'), dict(start=1), dict(end=12),
                       dict(offset=.25), dict(angle=7), dict(opacity=75), dict(motion='rotate')):
            other = copy.deepcopy(p)
            other['layers'][-1].update(change)
            self.assertIsNone(cache._candidate(other, 'ffprobe'))
        extra = copy.deepcopy(p)
        extra['layers'][2].update(path='extra.mov', enabled=True)
        self.assertIsNone(cache._candidate(extra, 'ffprobe'))
        with patch.dict(self.photo, color_range='tv'):
            self.assertIsNone(cache._candidate(p, 'ffprobe'))
        for change in (dict(start_time=1), dict(avg_frame_rate='29/1'), dict(nb_frames=17999)):
            with patch.dict(self.stream, change):
                self.assertIsNone(cache._candidate(p, 'ffprobe'))

    def test_low_disk_short_queue_and_non_nvenc(self):
        with patch.object(cache, '_encode') as build:
            self.space.return_value.free = 512*1024**2
            with self.shared() as entries:
                self.assertEqual(entries, {})
            self.space.return_value.free = 50*1024**3
            self.duration = 20
            with self.shared() as entries:
                self.assertEqual(entries, {})
            self.duration = 3100
            self.plans['auto'] = 'cpu'
            with self.shared() as entries:
                self.assertEqual(entries, {})
            self.plans['auto'] = 'nvenc'
            self.jobs = self.jobs[:1]
            with self.shared() as entries:
                self.assertEqual(entries, {})
            build.assert_not_called()

    def test_disk_error_or_cancel_leaves_no_scratch(self):
        for error in (OSError('full'), RuntimeError('unsupported'), engine.Cancelled()):
            with patch.object(cache, '_encode', side_effect=error):
                with self.shared() as entries:
                    self.assertEqual(entries, {})
                self.assertEqual(list(self.folder.iterdir()), [self.fx])
                self.assertEqual(self.stop.is_set(), isinstance(error, engine.Cancelled))

    def test_cached_read_failure_retries_same_nvenc_without_hidden_input(self):
        with patch.object(engine, '_render', side_effect=[RuntimeError('decode'), 'ok']) as render:
            out = engine.run(self.project, 'ff', 'fp', self.stop, output='foo.mp4',
                             codec=['-c:v','h264_nvenc'], prepared_fx=object())
            self.assertEqual(out, 'ok')
            first, retry = render.call_args_list
            self.assertIsNotNone(first.kwargs['prepared_fx'])
            self.assertNotIn('prepared_fx', retry.kwargs)
            self.assertTrue(first.kwargs['speedup'] and retry.kwargs['speedup'])
            self.assertEqual(first.kwargs['codec'], retry.kwargs['codec'])


FF, FP = shutil.which('ffmpeg-gpu'), shutil.which('ffprobe')


@unittest.skipUnless(FF and FP, 'Requires the bundled FFmpeg binaries')
class LosslessTests(unittest.TestCase):
    def test_every_pixel_and_loop_boundary(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            jpg, movie = folder/'1.jpg', folder/'snow.mp4'
            def ff(*args):
                subprocess.check_call([FF, '-v', 'error', '-f', 'lavfi', '-i', *args],
                                      timeout=20, creationflags=engine.NOWIN)
            ff('testsrc2=s=128x72:r=30', '-frames:v', '1', '-pix_fmt', 'yuvj420p', jpg)
            ff('testsrc2=s=128x72:r=60:d=11', '-c:v', 'libx264', '-colorspace', 'bt709', movie)
            p = engine.default_project()
            p['layers'][0].update(path=str(jpg), motion='', scale=100)
            p.update(duration=60, fps=30)
            layer = p['layers'][story_effects.set_effect(p, movie)]
            info = engine.probe(FP, movie)
            size = (128, 72)
            chain = engine._visual(layer, info, *size, 30, 0, 0, 11, False, None, cache_jpeg=True)
            stamp = cache._stamp(movie)
            key = (str(movie), stamp, size, 30, 330, chain)
            cancel = threading.Event()
            path = cache._encode(FF, folder, key, 100*1024**2, cancel, lambda percent: None)
            entry = cache.Prepared(path, layer.copy(), stamp, size, 30, 11)
            def raw(prepared):
                cmd, _, _ = engine._command(p, FF, FP, folder, 0, 23.2, size, 30, True,
                                             cancel, speedup=True, prepared_fx=prepared)
                self.assertEqual(str(path) in cmd, prepared is not None)
                return subprocess.check_output(cmd + ['-r:v', '30', '-fps_mode:v', 'cfr',
                                                       '-f', 'rawvideo', '-threads', '1', '-'],
                                               cwd=folder, timeout=20, creationflags=engine.NOWIN)
            original = raw(None)
            self.assertEqual(len(original), 696*128*72*3//2)
            self.assertTrue(original == raw(entry), 'Color, alpha, timing or pixels changed')


if __name__ == '__main__':
    unittest.main()
