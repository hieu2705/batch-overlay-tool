"""Run with python -m unittest test_trim. Uses only synthetic input files."""
import array
import io
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

import batch_overlay_tool as tool


class TrimTests(unittest.TestCase):
    def test_legacy_and_per_folder(self):
        legacy = tool.validate_preset({})
        self.assertEqual(legacy['trim_mode'], tool.TRIM_OFF)
        self.assertEqual((legacy['trim_start'], legacy['trim_end']), (0, 0))
        params = dict(tool.DEFAULTS, _folder_profiles={
            tool.folder_identity('A'): {'trim_mode': tool.TRIM_DROP},
            tool.folder_identity('B'): {'trim_mode': tool.TRIM_KEEP},
        })
        self.assertEqual(tool.output_stem(tool.folder_params(params, 'A'), 'test.mp4'), 'test_bo5s')
        self.assertEqual(tool.output_stem(tool.folder_params(params, 'B'), 'test.mp4'), 'test_dau5s')
        self.assertEqual(tool.output_stem(tool.folder_params(params, 'C'), 'test.mp4'), 'test')

    def test_custom_profiles_and_filenames(self):
        def settings(start, end):
            return dict(trim_mode=tool.TRIM_CUSTOM, trim_start=start, trim_end=end)

        folders = {'A': settings(1.25, 2.5), 'B': settings(2.5, 1.25)}
        profiles = tool.migrate_folder_profiles(dict(queue=list(folders), folder_settings=folders))
        params = dict(tool.DEFAULTS, _folder_profiles=profiles)
        for folder, values in folders.items():
            actual = tool.folder_params(params, folder)
            self.assertEqual({k: actual[k] for k in values}, values)
        cuts = ((0, 0), (1.25, 2.5), (2.5, 1.25), (1.25, 0), (0, 1.25), (1.26, 2.5))
        names = [tool.output_stem(dict(tool.DEFAULTS, **settings(a, b)), 'clip.mov') for a, b in cuts]
        self.assertEqual(names[0], 'clip')
        self.assertEqual(len(set(names)), len(cuts))
        self.assertEqual(tool.output_stem(settings(5, 0), 'clip.mov'), 'clip_bo5s')

    def test_invalid_custom_presets(self):
        for key in ('trim_start', 'trim_end'):
            for value in (-0.01, float('nan'), float('inf'), True, 'bad'):
                with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                    tool.validate_preset({'trim_mode': tool.TRIM_CUSTOM, key: value})

    def test_boundaries(self):
        for dur in (2.8, 5):
            info = dict(dur=dur)
            self.assertEqual(tool.source_range(tool.TRIM_DROP, info), (5, 0))
            self.assertEqual(tool.source_range(tool.TRIM_KEEP, info), (0, dur))
        info = dict(dur=5.06, video_dur=5)
        self.assertEqual(tool.source_range(tool.TRIM_DROP, info), (5, 0))
        self.assertEqual(tool.source_range(tool.TRIM_OFF, info), (0, 5.06))

    def test_custom_range(self):
        info = dict(dur=8.04, video_dur=8)
        self.assertEqual(tool.source_range(tool.TRIM_CUSTOM, info, 0, 0), (0., 8.04))
        for start, end, expected in ((0, 1.5, 6.5), (1.5, 0, 6.5), (1.25, 2.5, 4.25),
                                     (7.5, .5, 0), (2, 8, 0), (9, 0, 0)):
            with self.subTest(start=start, end=end):
                offset, duration = tool.source_range(tool.TRIM_CUSTOM, info, start, end)
                if expected:
                    self.assertEqual(offset, start)
                self.assertEqual(duration, expected)
        # Subtracting the cuts one by one can leave a phantom 5.55e-17 second clip.
        self.assertEqual(tool.source_range(tool.TRIM_CUSTOM, dict(dur=1.), .7, .3)[1], 0.)
        for mode in (tool.TRIM_OFF, tool.TRIM_DROP, tool.TRIM_KEEP):
            self.assertEqual(tool.source_range(mode, info, 3.5, 4.25), tool.source_range(mode, info))


@unittest.skipUnless(tool.FFMPEG and tool.FFPROBE and tool.Image, 'Requires FFmpeg, ffprobe and Pillow')
class TrimMediaTests(unittest.TestCase):
    @staticmethod
    def ffmpeg(*args):
        return subprocess.check_output([tool.FFMPEG, '-nostdin', '-v', 'error', *args],
                                       timeout=45, creationflags=tool.NOWIN)

    @classmethod
    def setUpClass(cls):
        cls.directory = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.directory.cleanup)
        cls.root = Path(cls.directory.name)
        cls.src = str(cls.root / 'test.mp4')
        cls.bg = str(cls.root / 'bg.mp4')
        cls.ffmpeg('-f', 'lavfi', '-i', 'color=red:s=320x180:r=25:d=5',
                   '-f', 'lavfi', '-i', 'color=blue:s=320x180:r=25:d=3',
                   '-f', 'lavfi', '-i', 'sine=f=440:r=48000:d=5',
                   '-f', 'lavfi', '-i', 'sine=f=880:r=48000:d=3',
                   '-filter_complex', '[0:v][2:a][1:v][3:a]concat=n=2:v=1:a=1[v][a]',
                   '-map', '[v]', '-map', '[a]', '-c:v', 'libx264', '-g', '250',
                   '-sc_threshold', '0', '-c:a', 'aac', cls.src)
        cls.ffmpeg('-f', 'lavfi', '-i', 'color=yellow:s=320x180:r=25:d=1.52', cls.bg)

    def render(self, p, src):
        out = str(self.root / (tool.output_stem(p, src) + '_export.mp4'))
        cmd = tool.build_cmd(p, self.bg, src, None, out, 'cpu', 'fast', tool.probe(src), False)
        subprocess.run(cmd, check=True, capture_output=True, timeout=45, creationflags=tool.NOWIN)
        return out

    def assert_clip(self, p, start, end):
        out = self.render(p, self.src)
        seconds = round(8 - start - end, 6)
        self.assertAlmostEqual(tool.probe(out)['dur'], seconds, delta=.001)
        self.assertEqual(tool.probe(self.src)['dur'], 8)
        # Keep the center 2x2 pixels of each frame, including the red-to-blue transition.
        raw = self.ffmpeg('-i', out, '-vf', 'crop=2:2,format=rgb24', '-f', 'rawvideo', '-')
        self.assertEqual(len(raw), round(seconds * 25) * 12)
        for frame in range(round(seconds * 25)):
            channel = 0 if frame < round((5 - start) * 25) else 2
            self.assertGreater(raw[12 * frame + channel], 235)
            self.assertLess(raw[12 * frame + 1], 20)
        audio = array.array('h', self.ffmpeg('-i', out, '-vn', '-ar', '48000',
                                             '-ac', '1', '-f', 's16le', '-'))
        self.assertAlmostEqual(len(audio), round(seconds * 48000), delta=1024)
        # Sample a half-second of tone near each edge, and check the preview at that edge.
        for t, channel in ((0., 0 if start < 5 else 2), (seconds, 0 if end >= 3 else 2)):
            index = round((seconds - .6 if t else .1) * 48000)
            window = audio[index:index + 24000]
            crossings = sum(a < 0 <= b for a, b in zip(window, window[1:]))
            self.assertAlmostEqual(crossings, 220 if channel == 0 else 440, delta=3)
            if t and p['trim_mode'] == tool.TRIM_OFF:
                t -= .2  # The original full-length preview loops at the endpoint.
            png, err = tool.grab_full(p, self.bg, self.src, None, t, 320, 180)
            self.assertTrue(png, err)
            pixel = tool.Image.open(io.BytesIO(png)).convert('RGB').getpixel((160, 90))
            self.assertGreater(pixel[channel], 235)
            self.assertLess(pixel[1], 20)

    def test_render_and_preview(self):
        for mode, start, end in ((tool.TRIM_OFF, 0, 0), (tool.TRIM_DROP, 5, 0), (tool.TRIM_KEEP, 0, 3)):
            with self.subTest(mode=mode):
                self.assert_clip(dict(tool.DEFAULTS, trim_mode=mode, canvas='320x180'), start, end)

    def test_custom_render_and_preview(self):
        # Every cut here lies on a frame boundary at 25 fps.
        for start, end in ((3.8, 1.6), (5.2, 0), (0, 3.0), (1.24, 3.04)):
            with self.subTest(start=start, end=end):
                p = dict(tool.DEFAULTS, trim_mode=tool.TRIM_CUSTOM, trim_start=start,
                         trim_end=end, canvas='320x180')
                self.assert_clip(p, start, end)

    def test_silent_source(self):
        silent = str(self.root / 'silent.mp4')
        self.ffmpeg('-i', self.src, '-an', '-c:v', 'copy', silent)
        p = dict(tool.DEFAULTS, trim_mode=tool.TRIM_CUSTOM, trim_start=2.4, trim_end=1.2,
                 canvas='320x180')
        self.assertAlmostEqual(tool.probe(self.render(p, silent))['dur'], 4.4, delta=.001)

    def test_subframe_cut(self):
        # A 25 fps video and AAC audio have different time bases.
        p = dict(tool.DEFAULTS, trim_mode=tool.TRIM_CUSTOM, trim_start=1.25, trim_end=2.5,
                 canvas='320x180')
        out = self.render(p, self.src)
        self.assertAlmostEqual(tool.probe(out)['dur'], 4.25, delta=.04)
        audio = self.ffmpeg('-i', out, '-vn', '-ar', '48000', '-ac', '1', '-f', 's16le', '-')
        self.assertAlmostEqual(len(audio) // 2, 204000, delta=1024)

    def test_gpu_commands(self):
        for mode, start, end in ((tool.TRIM_DROP, 5., 0.), (tool.TRIM_CUSTOM, 1.25, 2.5)):
            p = dict(tool.DEFAULTS, trim_mode=mode, canvas='320x180', trim_start=start, trim_end=end)
            for encoder in (None, os.path.join(self.root, 'other.exe')):
                with self.subTest(mode=mode, encoder=encoder):
                    cmd = tool.build_gpu_cmd(p, self.bg, self.src, None, 'out.mp4', 'nvenc', 'fast',
                                             tool.probe(self.src), tool.FFMPEG, encode_binary=encoder)
                    if encoder:
                        self.assertNotIn('-ss', cmd.consumer)
                        cmd = cmd.producer
                    self.assertEqual(cmd.count('-ss'), 1)
                    self.assertEqual(cmd[cmd.index('-ss') + 1:cmd.index(self.src)], [f'{start:.6f}', '-i'])
                    self.assertEqual(float(cmd[cmd.index('-t') + 1]), 8 - start - end)


if __name__ == '__main__':
    unittest.main()
