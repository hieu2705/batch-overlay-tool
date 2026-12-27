"""A JPEG may probe as one 25 fps frame. Seeking into it discards that frame."""
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import patch

from PIL import Image

from premiere_motion import builtin_motions
import story_render as render


FFMPEG, FFPROBE = shutil.which('ffmpeg'), shutil.which('ffprobe')
SIZE = (160, 90)


class StillSeekTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.stop = threading.Event()
        self.p = render.default_project()
        self.photo, self.source, self.badge, self.effect = self.p['layers']

    def test_stills_never_seek_but_source_and_animated_effect_keep_their_clocks(self):
        self.p.update(source='video.mp4', trim_start=2, trim_end=1)
        self.source.update(enabled=True)
        self.photo.update(path='slide.JPG', start=.35, offset=.03)
        self.effect.update(path='animation.gif', start=.2, offset=.25)

        def probe(binary, path):
            duration = {'video.mp4': 10, 'animation.gif': 2}.get(path, .04)
            return dict(w=160, h=90, dur=duration, audio=path == 'video.mp4')

        with patch.object(render, 'probe', side_effect=probe), patch.object(render.accel, 'binary_for', return_value=None):
            for suffix in sorted(render.IMAGES):
                self.badge.update(path='badge' + suffix, offset=.012)
                for export, seconds, fast in ((False, None, False), (False, .2, False),
                                              (True, 3, False), (True, 3, True)):
                    with self.subTest(suffix=suffix, export=export, seconds=seconds, fast=fast):
                        cmd, _, _ = render._command(self.p, 'ffmpeg', 'ffprobe', self.root, 1.35,
                                                   seconds, SIZE, 30, export, self.stop, speedup=fast)
                        # The video and audio both seek by the source trim plus
                        # the project clock. No extra seeks for either still.
                        seeks = [float(cmd[i+1]) for i, arg in enumerate(cmd) if arg == '-ss']
                        graph = (self.root / 'graph.txt').read_text(encoding='ascii')
                        self.assertIn('t+1.0000000', graph)
                        if export:
                            self.assertEqual(seeks, [3.35, 3.35])
                            self.assertEqual(cmd.count('-stream_loop'), 1)
                            self.assertIn('trim=start=1.4000000', graph)
                        else:
                            self.assertEqual(seeks, [3.35, 1.4])
                            self.assertNotIn('-stream_loop', cmd)

    @unittest.skipUnless(FFMPEG and FFPROBE, 'Requires ffmpeg and ffprobe on PATH')
    def test_progressive_jpegs_survive_scrub_playback_trial_and_full_export(self):
        photo, badge = self.root / 'nền.JPG', self.root / 'badge.jpeg'
        # The bundled FFprobe reports 0.04 seconds for these large JPEGs,
        # whereas smaller JPEGs can report zero and mask this regression.
        image = Image.new('RGB', (1280, 720), 'red')
        image.paste('lime', (320, 180, 960, 540))
        image.save(photo, progressive=True)
        Image.new('RGB', image.size, 'blue').save(badge, progressive=True)
        self.p.update(duration=2.8, fps=30)
        self.photo.update(path=str(photo), start=.2, scale=100, motion=builtin_motions()[-1].name)
        self.badge.update(path=str(badge), x=80, y=20, scale=20, offset=.015)
        at = 2.5

        def preview(t, seconds=None):
            frames = []
            render.run(self.p, FFMPEG, FFPROBE, self.stop, size=SIZE, at=t, seconds=seconds,
                       frame=lambda _, frame: frames.append(frame))
            return frames[0]

        def exported(name, start, seconds, seek):
            path = self.root / name
            render.run(self.p, FFMPEG, FFPROBE, self.stop, output=path, size=SIZE, at=start, seconds=seconds)
            raw = subprocess.check_output(
                [FFMPEG, '-nostdin', '-v', 'error', '-ss', str(seek), '-i', path, '-frames:v', '1',
                 '-f', 'rawvideo', '-pix_fmt', 'rgb24', '-'],
                timeout=20, creationflags=render.NOWIN)
            return Image.frombytes('RGB', SIZE, raw)

        def green_span(frame):
            return sum(frame.getpixel((x, 45))[1] > 128 for x in range(160))

        full = exported('full.mp4', 0, None, at)
        trial = exported('trial.mp4', at, .2, 0)
        self.assertGreater(green_span(full), green_span(preview(.2)) + 8)
        for mode, frame in [('scrub', preview(at)), ('play', preview(at, .1)),
                            ('trial', trial), ('full', full)]:
            with self.subTest(mode=mode):
                self.assertGreater(frame.getpixel((8, 45))[0], 190)
                self.assertGreater(frame.getpixel((80, 45))[1], 190)
                self.assertGreater(frame.getpixel((128, 18))[2], 190)
                self.assertAlmostEqual(green_span(frame), green_span(full), delta=2)


if __name__ == '__main__':
    unittest.main()
