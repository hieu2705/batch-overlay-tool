"""An offset should skip only the start of a repeating effect's first cycle."""
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
import unittest

import story_render as engine


FFMPEG, FFPROBE = shutil.which('ffmpeg'), shutil.which('ffprobe')


def _ffmpeg(*args):
    return subprocess.check_output([FFMPEG, '-v', 'error', '-nostdin', *args], timeout=20,
                                   creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))


@unittest.skipUnless(FFMPEG and FFPROBE, 'Requires FFmpeg and FFprobe on PATH')
class LoopClockTests(unittest.TestCase):
    def test_offset_keeps_export_and_seek_in_phase_across_loops(self):
        with tempfile.TemporaryDirectory() as folder:
            effect = Path(folder) / 'effect.mp4'
            output = Path(folder) / 'result.mp4'
            # Three one-second segments, keyframes every 1/3 s. An input-side
            # seek to 0.6 s can silently omit the first GOP of each repeat.
            args = []
            for color in ('red', 'blue', 'lime'):
                args.extend(['-f', 'lavfi', '-i', f'color={color}:s=80x48:r=30:d=1'])
            _ffmpeg(*args, '-filter_complex', '[0:v][1:v][2:v]concat=n=3:v=1:a=0[v]',
                    '-map', '[v]', '-c:v', 'libx264', '-g', '10', '-sc_threshold', '0', effect)
            project = engine.default_project()
            project.update(fps=30, duration=10)
            project['layers'][0]['enabled'] = False
            project['layers'][2].update(path=str(effect), enabled=True, x=50, y=50,
                                        fit='width', scale=100, offset=.6)
            cancel = threading.Event()
            size = (80, 48)
            engine.run(project, FFMPEG, FFPROBE, cancel, size=size, output=output)
            raw = _ffmpeg('-i', output, '-pix_fmt', 'rgb24', '-f', 'rawvideo', '-')
            self.assertEqual(len(raw), 300 * 80 * 48 * 3)
            for t in (.1, 1.1, 2.35, 2.6, 3.3, 6., 7., 9.8):
                with self.subTest(time=t):
                    # Indices of the dominant RGB channel in red, blue and lime.
                    expected = (0, 2, 1)[int((t + .6) % 3)]
                    i = (round(t * 30) * 80 * 48 + 24 * 80 + 40) * 3
                    rendered = raw[i:i+3]
                    self.assertEqual(rendered.index(max(rendered)), expected)
                    samples = []
                    engine.run(project, FFMPEG, FFPROBE, cancel, size=size, at=t,
                               frame=lambda _, image: samples.append(image.getpixel((40, 24))))
                    self.assertEqual(len(samples), 1)
                    self.assertEqual(samples[0].index(max(samples[0])), expected)


if __name__ == '__main__':
    unittest.main()
