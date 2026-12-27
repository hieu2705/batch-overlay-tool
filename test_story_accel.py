"""Offline tests for photo acceleration. No FFmpeg, CUDA or source media needed."""
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from premiere_motion import Motion
import story_accel as accel
import story_batch as batch
import story_render as render


TILT = Motion('Tilt', 2, rotation=((0, 0), (1, 3), (2, 0)))
BOTH = Motion('Both', 6, rotation=TILT.rotation, scale=((0, 1), (1.5, 1.3), (3, 1)))
NVENC = ['-c:v', 'h264_nvenc', '-preset', 'p4', '-rc', 'vbr', '-cq', '22', '-b:v', '0']


class PhotoCycleTests(unittest.TestCase):
    def setUp(self):
        self.photo = render.default_project()['layers'][0]

    def test_whole_sampled_cycles_even_at_fractional_speed(self):
        # 50/1.2 = 125/3 frames. One integral-frame repeat spans 3 cycles.
        self.photo['speed'] = 1.2
        self.assertEqual(accel.period(self.photo, TILT, 25), 125)
        self.photo['speed'] = 1.25
        # At 30 fps, 2s and 3s tracks need respectively 48 and 72 frames.
        self.assertEqual(accel.period(self.photo, BOTH, 30), 144)
        self.photo['shake'] = 0
        self.assertEqual(accel.period(self.photo, BOTH, 30), 72)
        self.photo.update(shake=-100, zoom=0)
        self.assertEqual(accel.period(self.photo, BOTH, 30), 48)
        self.photo['shake'] = 0
        self.assertEqual(accel.period(self.photo, BOTH, 30), 1)
        self.assertEqual(accel.period(self.photo, None, 30), 1)

    def test_rotation_table_uses_photo_clock_without_zoom_phase(self):
        self.photo['speed'] = 1.25
        base = accel.rotation_table(self.photo, BOTH, 30, 0)
        self.assertEqual(len(base), 48)
        self.assertEqual(base[0][1], 0)
        self.assertGreater(base[24][1], 0)
        self.assertEqual(accel.rotation_table(self.photo, BOTH, 30, .8), base[24:] + base[:24])
        self.photo['shake'] = 0
        self.assertEqual(accel.rotation_table(self.photo, BOTH, 30, 0), [])

    def test_large_rotation_or_unbounded_cycle_uses_reference_filter(self):
        self.photo['angle'] = 44
        self.assertEqual(accel.rotation_table(self.photo, TILT, 30, 0), [])
        self.photo.update(angle=0, speed=.05)
        self.assertEqual(accel.period(self.photo, TILT, 30), 1200)
        self.assertEqual(accel.rotation_table(self.photo, TILT, 30, 0), [])
        self.assertEqual(accel.cache_frames(self.photo, TILT, 30, (64, 36), 60), 0)

    def test_redundant_zero_rotation_keys_keep_zoom_only(self):
        motion = Motion('Zoom', 3, scale=BOTH.scale, rotation=((0, 0), (1, 0), (2, 0)))
        self.assertEqual(accel.rotation_table(self.photo, motion, 30, 0), [])
        self.assertEqual(accel.period(self.photo, motion, 30), 90)

    def test_no_repeating_discontinuous_motion_at_loop_boundary(self):
        motion = Motion('Jump', 2, rotation=((0, 0), (2, 3)))
        self.assertEqual(accel.rotation_table(self.photo, motion, 30, 0), [])
        self.assertEqual(accel.cache_frames(self.photo, motion, 30, (1280, 720), 60), 0)

    def test_zoom_pixel_ties_are_recomputed_at_their_actual_timestamp(self):
        motion = Motion('Zoom', 2, scale=((0, 1), (1, 1.1), (2, 1)))
        # At 30 fps, width 100 increases by 1/3 per frame and is odd at 3, 9, ...
        self.assertEqual(accel.rounding_frames(self.photo, motion, 60, 30, 0, 100),
                         'eq(mod(n,6),3)')
        constant = Motion('Fixed', 2, scale=((0, 1.01),))
        self.assertIsNone(accel.rounding_frames(self.photo, constant, 1, 30, 0, 100))

    @patch.object(accel.psutil, 'virtual_memory', return_value=SimpleNamespace(available=0))
    def test_memory_drop_before_second_cache_avoids_splitting_rotated_frames(self, _ram):
        plan, chain = dict(cycle=180, reserved=1000), []
        with patch.object(accel, 'rounding_frames', return_value='eq(mod(n,6),3)'):
            accel.plan_zoom(plan, self.photo, BOTH, 30, 0, 60, 1280, 720, 'scale', chain)
        self.assertEqual(plan['cycle'], 0)
        self.assertEqual(chain, ['scale'])

    @patch.object(accel.psutil, 'virtual_memory')
    def test_usable_ram_boundary_and_minimum_reuse(self, ram):
        size = (1280, 720)
        reserved = (60 + 8) * (1280 + 64) * (720 + 32) * 3
        ram.return_value = SimpleNamespace(available=5*reserved-1)
        self.assertEqual(accel.cache_frames(self.photo, TILT, 30, size, 60), 0)
        ram.return_value.available += 1
        self.assertEqual(accel.cache_frames(self.photo, TILT, 30, size, 2.5), 60)
        self.assertEqual(accel.cache_frames(self.photo, TILT, 30, size, 2.49), 0)
        ram.side_effect = OSError('RAM unavailable')
        self.assertEqual(accel.cache_frames(self.photo, TILT, 30, size, 60), 0)

    @patch.object(accel.psutil, 'virtual_memory', return_value=SimpleNamespace(available=128*1024**3))
    def test_hard_memory_limit_even_with_plenty_of_ram(self, _ram):
        self.photo['speed'] = .1
        self.assertEqual(accel.cache_frames(self.photo, TILT, 30, (1280, 720), 60), 600)
        self.assertEqual(accel.cache_frames(self.photo, TILT, 30, (1920, 1080), 60), 0)


class StoryAccelerationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.work = Path(tmp.name)
        self.stop = threading.Event()
        self.project = render.default_project()
        self.project['layers'][0]['path'] = str(self.work / 'photo.jpg')
        self.output = self.work / 'out.mp4'

    def test_720p_default_preserves_1080p_projects(self):
        data = batch.session()
        self.assertEqual(self.project['size'], '1280x720')
        self.assertEqual(data['jobs'][0]['project']['size'], '1280x720')
        data['jobs'][0]['project']['size'] = '1920x1080'
        path = self.work / 'saved.story.json'
        batch.save_session(data, path)
        self.assertEqual(batch.read_session(path)['jobs'][0]['project']['size'], '1920x1080')
        self.assertEqual(batch.session()['jobs'][0]['project']['size'], '1280x720')

    def test_only_companion_of_absolute_binary_is_used(self):
        ff = self.work / 'ffmpeg.exe'
        gpu = self.work / 'ffmpeg-gpu.exe'
        self.assertIsNone(accel.binary_for(ff))
        gpu.touch()
        self.assertEqual(accel.binary_for(ff), gpu)
        self.assertIsNone(accel.binary_for('ffmpeg.exe'))

    def run_export(self, **kwargs):
        return render.run(self.project, 'ffmpeg', 'ffprobe', self.stop,
                          output=self.output, codec=NVENC[:], **kwargs)

    @patch.object(render, '_render')
    def test_opencl_failure_retries_once_preserving_encoder_quality_and_seek(self, process):
        process.side_effect = [RuntimeError('OpenCL init failed'), self.output]
        events = []
        self.assertEqual(self.run_export(at=1.75, seconds=10, report=events.append), self.output)
        self.assertEqual([c.kwargs['speedup'] for c in process.call_args_list], [True, False])
        for call in process.call_args_list:
            self.assertEqual(call.kwargs['codec'], NVENC)
            self.assertEqual((call.kwargs['output'], call.kwargs['at'], call.kwargs['seconds']),
                             (self.output, 1.75, 10))
        self.assertTrue(any('NVENC' in note for note in events))

    @patch.object(render, '_render', side_effect=RuntimeError('encoder failed'))
    def test_second_failure_is_not_swallowed(self, process):
        with self.assertRaisesRegex(RuntimeError, 'encoder failed'):
            self.run_export()
        self.assertEqual(process.call_count, 2)

    def test_cancellation_is_never_retried(self):
        def interrupted(*args, **kwargs):
            self.stop.set()
            raise RuntimeError('process stopped')
        for cause in (render.Cancelled(), interrupted):
            self.stop.clear()
            with self.subTest(cause=cause), patch.object(render, '_render', side_effect=cause) as process:
                with self.assertRaises(render.Cancelled):
                    self.run_export()
                process.assert_called_once()

    def test_preview_and_non_nvenc_exports_keep_reference_path(self):
        for target, codec in ((None, NVENC), (self.output, None), (self.output, ['-c:v', 'libx264']),
                              (self.output, ['-c:v', 'h264_qsv']), (self.output, ['-c:v', 'h264_amf'])):
            with self.subTest(output=target, codec=codec), patch.object(render, '_render') as process:
                render.run(self.project, 'ffmpeg', 'ffprobe', self.stop, output=target, codec=codec)
                process.assert_called_once()
                self.assertFalse(process.call_args.kwargs['speedup'])

    def graph(self):
        with patch.object(render, 'probe', return_value=dict(w=1920, h=1080, dur=0, audio=False)):
            render._command(self.project, 'ffmpeg', 'ffprobe', self.work, 0, None,
                            (1280, 720), 30, True, self.stop, speedup=True)
        return (self.work / 'graph.txt').read_text(encoding='ascii')

    @patch.object(accel, 'cache_frames', return_value=60)
    def test_partial_photo_is_not_repeated_outside_its_interval(self, cache):
        photo = self.project['layers'][0]
        for start, end in ((1, 0), (0, 15)):
            photo.update(start=start, end=end)
            self.assertNotIn('trim=end_frame=60', self.graph())
        cache.assert_not_called()

    @patch.object(accel, 'cache_frames', return_value=60)
    def test_only_photo_is_reused_before_other_layers_and_subtitles(self, _cache):
        self.project['layers'][2]['path'] = str(self.work / 'badge.png')
        self.project['subtitles']['cues'] = [dict(start=12, end=14, text='Subtitle')]
        graph = self.graph()
        self.assertEqual(graph.count('trim=end_frame=60'), 1)
        self.assertLess(graph.index('trim=end_frame=60'), graph.rindex('overlay='))
        self.assertLess(graph.rindex('overlay='), graph.index('ass=filename='))
        self.assertNotIn('program_opencl', graph)

    @patch.object(accel, 'cache_frames', return_value=0)
    @patch.object(accel, 'binary_for', return_value='ffmpeg-gpu.exe')
    def test_gpu_rotation_without_cache_and_other_layers_stay_separate(self, _binary, _cache):
        self.project['layers'][2].update(path=str(self.work / 'badge.png'), motion=render.DEFAULT_MOTION)
        graph = self.graph()
        self.assertEqual(graph.count('program_opencl='), 1)
        self.assertEqual(graph.count('hwupload'), 1)
        self.assertEqual(graph.count('hwdownload'), 1)
        self.assertLess(graph.index('hwdownload'), graph.index('overlay='))
        self.assertGreater(graph.index('rotate=a='), graph.index('overlay='))
        self.assertNotIn('trim=end_frame=', graph)
        self.assertIn('params[60]', (self.work / 'rotation.cl').read_text(encoding='ascii'))


if __name__ == '__main__':
    unittest.main()
