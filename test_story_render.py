"""End-to-end story tests with tiny generated clips and an isolated project."""
import array
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
import unittest

from PIL import Image

import premiere_motion
import story_render


FFMPEG = shutil.which('ffmpeg')
FFPROBE = shutil.which('ffprobe')
SIZE = 320, 180
CODEC = ['-c:v', 'libx264', '-preset', 'ultrafast', '-pix_fmt', 'yuv420p']


def _run(executable, *args):
    return subprocess.check_output([executable, '-v', 'error', *args], timeout=20,
                                   creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))


def _frame(path, time):
    raw = _run(FFMPEG, '-nostdin', '-ss', str(time), '-i', path, '-frames:v', '1',
               '-pix_fmt', 'rgb24', '-f', 'rawvideo', '-')
    return Image.frombytes('RGB', SIZE, raw)


@unittest.skipUnless(FFMPEG and FFPROBE, 'Requires ffmpeg and ffprobe on PATH')
class StoryRenderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.root = Path(tmp.name) / "Dự án 'mới'"
        cls.root.mkdir()
        cls.source = cls.root / 'nguồn.mp4'
        cls.photo = cls.root / 'hình nền.png'
        cls.badge = cls.root / 'góc.png'
        cls.clip = cls.root / 'hiệu ứng.mp4'
        # A non-keyframe cut at one second should land on red and 660 Hz.
        _run(FFMPEG, '-nostdin', '-f', 'lavfi', '-i', 'color=blue:s=320x180:r=25:d=1',
             '-f', 'lavfi', '-i', 'color=red:s=320x180:r=25:d=2',
             '-f', 'lavfi', '-i', 'sine=f=330:r=48000:d=1',
             '-f', 'lavfi', '-i', 'sine=f=660:r=48000:d=2',
             '-filter_complex', '[0:v][2:a][1:v][3:a]concat=n=2:v=1:a=1[v][a]',
             '-map', '[v]', '-map', '[a]', '-g', '100', '-sc_threshold', '0',
             '-c:v', 'libx264', '-c:a', 'aac', cls.source)
        _run(FFMPEG, '-nostdin', '-f', 'lavfi', '-i', 'color=blue:s=96x54:r=25:d=0.4',
             '-f', 'lavfi', '-i', 'sine=f=1200:r=48000:d=0.4',
             '-c:v', 'libx264', '-c:a', 'aac', cls.clip)
        Image.new('RGB', SIZE, (15, 155, 25)).save(cls.photo)
        badge = Image.new('RGBA', (64, 64))
        badge.paste((245, 8, 10, 255), (16, 16, 48, 48))
        badge.save(cls.badge)

    def setUp(self):
        self.project = story_render.default_project()
        self.project.update(source=str(self.source), fps=25, trim_start=1, trim_end=1, volume=100)
        self.image, self.video, self.right, self.left = self.project['layers']
        self.image.update(path=str(self.photo), enabled=True, x=50, y=50, scale=100, motion='')
        self.video.update(enabled=False)
        self.cancel = threading.Event()

    def preview(self, t):
        frames = []
        story_render.run(self.project, FFMPEG, FFPROBE, self.cancel, at=t, size=SIZE,
                         frame=lambda seconds, frame: frames.append(frame))
        self.assertEqual(len(frames), 1)
        self.assertEqual(frames[0].size, SIZE)
        return frames[0].convert('RGB')

    def render(self):
        path = self.root / (self._testMethodName + '.mp4')
        story_render.run(self.project, FFMPEG, FFPROBE, self.cancel, output=path,
                         size=SIZE, codec=CODEC)
        return path

    def test_photo_corner_overlays_and_trimmed_narration(self):
        self.right.update(enabled=True, path=str(self.badge), x=80, y=25, scale=20,
                          fit='width', motion='', opacity=100)
        self.left.update(enabled=True, path=str(self.clip), x=15, y=80, scale=20,
                         fit='width', motion='', opacity=100)
        result = self.render()
        # The effect is shorter than this seek time and must loop. Its audio is ignored.
        for frame in (self.preview(.8), _frame(result, .8)):
            for xy, color in (((160, 90), (15, 155, 25)), ((256, 45), (245, 8, 10)),
                              ((232, 45), (15, 155, 25)), ((48, 144), (0, 0, 255))):
                pixel = frame.getpixel(xy)
                self.assertLess(max(abs(a-b) for a, b in zip(pixel, color)), 20, (xy, pixel))
        info = json.loads(_run(FFPROBE, '-show_streams', '-of', 'json', result))
        self.assertEqual(sorted(s['codec_type'] for s in info['streams']), ['audio', 'video'])
        for stream in info['streams']:
            self.assertAlmostEqual(float(stream['duration']), 1., delta=.045)
        samples = array.array('h', _run(FFMPEG, '-nostdin', '-i', result, '-vn',
                                        '-ac', '1', '-ar', '48000', '-f', 's16le', '-'))
        section = samples[12000:36000]
        crossings = sum(a < 0 <= b for a, b in zip(section, section[1:]))
        self.assertAlmostEqual(crossings, 330, delta=3)

    def test_video_can_be_shown_independently(self):
        self.video.update(enabled=True, x=50, y=50, scale=25, fit='width', motion='', opacity=100)
        result = self.render()
        for frame in (self.preview(.2), _frame(result, .2)):
            self.assertGreater(frame.getpixel((160, 90))[0], 225)
            self.assertGreater(frame.getpixel((20, 10))[1], 130)

    def test_subtitles_follow_timing_and_position(self):
        self.project.update(trim_start=0, trim_end=2)
        captions = self.project['subtitles']
        captions.update(enabled=True, cues=[dict(start=.08, end=.48, text='Chào bạn')])
        captions['style'].update(delay=.24, size=120, x=50, y=70, color='#FFFF00')
        result = self.render()
        for t, visible in ((.2, False), (.4, True), (.84, False)):
            for frame in (self.preview(t), _frame(result, t)):
                strip = frame.crop((65, 100, 255, 152))
                # Neither green background nor black panel contributes yellow pixels.
                self.assertEqual(strip.getchannel('R').getextrema()[1] > 180, visible, t)

    def test_zoom_at_seek_matches_rendered_clock(self):
        slide = self.root / 'slide.png'
        marker = Image.new('RGB', SIZE)
        marker.paste('white', (96, 54, 224, 126))
        marker.save(slide)
        self.project.update(trim_start=0, trim_end=0)
        self.image.update(path=str(slide), motion=premiere_motion.builtin_motions()[-1].name)
        result = self.render()
        widths = []
        for t in (0, 2.4):
            def span(frame):
                return sum(frame.getpixel((x, 90))[0] > 128 for x in range(320))
            widths.append(span(_frame(result, t)))
            self.assertAlmostEqual(span(self.preview(t)), widths[-1], delta=3)
        self.assertGreater(widths[1], widths[0] + 10)

    def test_saved_project_retains_overlay_timing_and_transparency(self):
        self.right.update(path=str(self.badge), enabled=True, x=75, y=50, scale=20,
                          opacity=50, start=.2, end=.8)
        path = self.root / 'bố cục.json'
        story_render.save_project(self.project, path)
        saved = story_render.load_project(path)
        self.assertEqual(saved, self.project)
        self.project = saved
        result = self.render()
        for t, red in ((.12, 15), (.44, 130), (.88, 15)):
            for frame in (self.preview(t), _frame(result, t)):
                self.assertAlmostEqual(frame.getpixel((240, 90))[0], red, delta=15)
        self.project['layers'][0].update(left=75, right=75)
        with self.assertRaises(ValueError):
            story_render.save_project(self.project, path)
        self.assertEqual(story_render.load_project(path)['layers'][0]['left'], 0)

    def test_cancel_during_export_keeps_partial_files_out_of_project(self):
        target = self.root / 'stop.mp4'
        before = set(self.root.iterdir())
        with self.assertRaises(story_render.Cancelled):
            story_render.run(self.project, FFMPEG, FFPROBE, self.cancel, output=target,
                             size=SIZE, codec=CODEC, progress=lambda _: self.cancel.set())
        self.assertEqual(set(self.root.iterdir()), before)

    def test_existing_output_is_protected(self):
        target = self.root / (self._testMethodName + '.mp4')
        target.write_bytes(b'keep this output')
        with self.assertRaises(FileExistsError):
            self.render()
        self.assertEqual(target.read_bytes(), b'keep this output')


if __name__ == '__main__':
    unittest.main()
