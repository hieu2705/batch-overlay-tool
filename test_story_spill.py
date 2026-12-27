"""Green-screen FX should keep white edges and reuse only safe video cycles."""
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from PIL import Image

import story_accel as accel
import story_effects as fx
import story_render as engine


FF, FP = shutil.which('ffmpeg'), shutil.which('ffprobe')


class GreenScreenTests(unittest.TestCase):
    def test_isolated_key_and_order(self):
        layer = fx.new_effect()

        def graph(**changes):
            return engine._visual(dict(layer, **changes), dict(w=320, h=180),
                                  1280, 720, 30, 0, 0, 17, False, None)

        chain = graph(key='#00ff00')
        self.assertLess(chain.index('fps='), chain.index('scale='))
        self.assertLess(chain.index('colorkey='), chain.index('despill='))
        self.assertIn('alpha=0', chain)
        for change in (dict(kind='photo'), dict(kind='source'), dict(key='#000000'), dict(key='')):
            self.assertNotIn('despill', graph(**change))
        self.assertNotIn('colorkey', graph(key=''))

    @patch.object(accel.psutil, 'virtual_memory')
    def test_reuse_only_complete_short_constant_rate_cycles(self, ram):
        ram.return_value = SimpleNamespace(available=24*1024**3)
        stream = dict(nb_frames='300', r_frame_rate='30/1', avg_frame_rate='30/1',
                      start_time='0.000000', duration='10.000000')
        size = (1280, 720)
        self.assertEqual(accel.effect_cycle(stream, 30, size, 30), 300)
        for changes in (dict(start_time=1), dict(duration=10.08), dict(nb_frames='N/A'),
                        dict(avg_frame_rate='30000/1001'), dict(r_frame_rate='0/0')):
            self.assertFalse(accel.effect_cycle(dict(stream, **changes), 30, size, 30))
        self.assertFalse(accel.effect_cycle({}, 30, size, 30))
        self.assertFalse(accel.effect_cycle(stream, 24, size, 30))
        self.assertFalse(accel.effect_cycle(stream, 30, size, 10))
        self.assertFalse(accel.effect_cycle(stream, 30, (1920, 1080), 30))
        ram.return_value.available = 1024**3
        self.assertFalse(accel.effect_cycle(stream, 30, size, 30))

    @unittest.skipUnless(FF and FP, 'Needs FFmpeg')
    def test_white_snow_colored_logo_and_green_background(self):
        with tempfile.TemporaryDirectory() as tmp:
            tile = Path(tmp) / 'edge.png'
            colors = [(0, 255, 0), (146, 255, 146), (255, 255, 255), (230, 10, 10)]
            pic = Image.new('RGB', (128, 72))
            for i, color in enumerate(colors):
                pic.paste(color, (32*i, 0, 32*(i+1), 72))
            pic.save(tile)
            p = engine.default_project()
            p['layers'][0]['enabled'] = False
            p['background'] = '#208040'
            fx.set_effect(p, tile)
            images = []
            engine.run(p, FF, FP, threading.Event(), size=pic.size,
                       frame=lambda _, image: images.append(image))
            base, edge, snow, logo = [images[0].getpixel((x, 36)) for x in (16, 48, 80, 112)]
            self.assertLess(max(abs(a-b) for a, b in zip(base, (32, 128, 64))), 9)
            self.assertGreater(min(edge), 220)
            self.assertLess(max(edge)-min(edge), 9)
            self.assertGreater(min(snow), 245)
            self.assertGreater(logo[0], 210)
            self.assertLess(max(logo[1:]), 24)

    @unittest.skipUnless(FF and FP, 'Needs FFmpeg')
    def test_cached_frames_match_uncached_through_partial_last_cycle(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            movie = work / 'green.mp4'
            subprocess.check_call([FF, '-v', 'error', '-nostdin', '-f', 'lavfi', '-i',
                                   'testsrc2=size=96x54:rate=30:duration=1', '-c:v', 'libx264', movie],
                                  creationflags=engine.NOWIN, timeout=15)
            p = engine.default_project()
            p['layers'][0]['enabled'] = False
            fx.set_effect(p, movie)

            def frames(cache):
                cmd, _, _ = engine._command(p, FF, FP, work, 0, 2.4, (96, 54), 30,
                                             True, threading.Event(), speedup=cache)
                graph = (work / 'graph.txt').read_text(encoding='ascii')
                self.assertEqual('loop=loop=-1:size=30' in graph, cache)
                return subprocess.check_output(cmd + ['-f', 'rawvideo', '-threads', '1', '-'],
                                               cwd=work, creationflags=engine.NOWIN, timeout=15)
            raw = frames(True)
            self.assertEqual(len(raw), 72*96*54*3//2)
            self.assertEqual(raw, frames(False))


if __name__ == '__main__':
    unittest.main()
