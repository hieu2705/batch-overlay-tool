"""Subtitle timing, safe formatting and optional FFmpeg integration tests."""
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

import story_captions as captions


class CaptionTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.track = self.root / 'captions.ass'
        self.row = dict(start=.1, end=.3, text='Xin chào Việt Nam\n¿Cómo estás?')

    def test_srt_utf16_and_round_trip(self):
        path = self.root / 'lời thoại.srt'
        path.write_text('1\n00:00:00,100 --> 00:00:00,300\n<i>Xin chào Việt Nam</i>\n'
                        '¿Cómo estás?\n', encoding='utf-16')
        self.assertEqual(captions.load_cues(path), [self.row])
        late = dict(start=3600.125, end=3601.125, text='¡Un nuevo día!')
        captions.save_srt(path, [late, self.row])
        self.assertEqual(captions.load_cues(path), [self.row, late])

    def test_vtt_ignores_metadata_and_karaoke_tags(self):
        path = self.root / 'sample.vtt'
        path.write_text('WEBVTT\n\nNOTE a comment\n\nsample\n'
                        '00:59.500 --> 01:01.150 line:92%\n<v An><c.yellow>Trái</c> '
                        '&amp; <01:00.000>phải\n', encoding='utf-8-sig')
        self.assertEqual(captions.load_cues(path), [dict(start=59.5, end=61.15, text='Trái & phải')])

    def test_ass_import_overrides_and_drawing(self):
        self.track.write_text(
            '[Events]\nFormat: Start, End, Text\n'
            'Comment: 0:00:00.00,0:00:01.00,Hidden\n'
            'Dialogue: 0:00:00.00,0:00:01.00,{\\p1}m 0 0 l 1 0 0 1\n'
            'Dialogue: 0:00:00.10,0:00:00.30,{\\pos(1,9)}Xin chào, Việt Nam\\N¿Cómo estás?\n',
            encoding='utf-8')
        self.assertEqual(captions.load_cues(self.track),
                         [dict(self.row, text='Xin chào, Việt Nam\n¿Cómo estás?')])

    def test_shift_clips_earlier_cues_and_preserves_original_timing(self):
        cues = [dict(self.row, start=0, end=.1), self.row]
        style = dict(delay=-.04, color='#12ABEF', bold=True)
        captions.write_ass(self.track, cues, style, 640, 360, offset=.11)
        text = self.track.read_text('utf-8-sig')
        self.assertEqual(text.count('Dialogue:'), 1)
        self.assertIn('0:00:00.00,0:00:00.15', text)
        self.assertIn('&H00EFAB12', text)
        self.assertEqual(cues[1]['start'], .1)

    def test_untrusted_text_and_style(self):
        for style in (dict(x='nan'), dict(delay='inf'), dict(color='#123456\n'),
                      dict(font='Arial\n[Events]'), dict(font='Arial,999')):
            with self.subTest(style=style), self.assertRaises(ValueError):
                captions.validate_style(style)
        for row in (dict(self.row, end=.01), dict(self.row, start=-1), dict(self.row, text='')):
            with self.assertRaises(ValueError):
                captions.validate_cues([row])
        row = dict(self.row, text='{\\pos(0,0)}Xin chào\nDialogue: 1,0:00:00.00')
        captions.write_ass(self.track, [row], {}, 1920, 1080)
        text = self.track.read_text('utf-8-sig')
        self.assertNotIn('\\pos(0,0)', text)
        self.assertEqual(sum(line.startswith('Dialogue:') for line in text.splitlines()), 1)

    def test_two_lines_default_without_changing_original_srt(self):
        self.assertTrue(captions.validate_style({})['two_lines'])
        with self.assertRaises(ValueError):
            captions.validate_style({'two_lines': 'yes'})
        long = 'Một buổi sáng trời xanh\nchúng tôi cùng đi bộ\nqua khu vườn\nđầy hoa và ánh nắng.'
        cues = [dict(self.row, text=long), dict(start=1, end=2, text='Chào bạn')]
        captions.write_ass(self.track, cues, dict(width=30), 1280, 720)
        track = self.track.read_text('utf-8-sig')
        self.assertIn('WrapStyle: 2', track)
        events = [line for line in track.splitlines() if line.startswith('Dialogue:')]
        self.assertEqual(len(events), 2)
        self.assertEqual(events[0].count(r'\N'), 1)
        self.assertIn(r'\fs', events[0])
        self.assertNotIn(r'\fs', events[1])
        self.assertNotIn(r'\N', events[1])
        text = events[0].partition('}')[2].replace(r'\N', ' ')
        self.assertEqual(text.split(), long.split())
        self.assertEqual(cues[0]['text'], long)
        captions.write_ass(self.track, cues, dict(two_lines=False), 1280, 720)
        legacy = self.track.read_text('utf-8-sig')
        self.assertIn('WrapStyle: 1', legacy)
        self.assertIn(long.replace('\n', r'\N'), legacy)
        srt = self.root/'original.srt'
        captions.save_srt(srt, cues)
        self.assertEqual(captions.load_cues(srt), cues)

    def test_overlaps_seek_and_delayed_boundary(self):
        cues = [dict(start=0, end=.6, text='Dòng một'), dict(start=.4, end=1, text='Dòng hai')]
        captions.write_ass(self.track, cues, dict(delay=.1), 1280, 720)
        rows = self.track.read_text('utf-8-sig').split('Dialogue: ')[1:]
        self.assertEqual(len(rows), 3)
        self.assertIn(r'Dòng một\NDòng hai', rows[1])
        self.assertIn('0:00:00.50,0:00:00.70', rows[1])
        captions.write_ass(self.track, cues, dict(delay=.1), 1280, 720, offset=.7)
        text = self.track.read_text('utf-8-sig')
        self.assertNotIn('Dòng một', text)
        self.assertIn('0:00:00.00,0:00:00.40', text)
        self.assertIn('Dòng hai', text)

    def test_per_cue_fit_for_portrait_and_unbroken_text(self):
        raw = '風の音が聞こえる静かな森の小道を歩いています'
        captions.write_ass(self.track, [dict(self.row, text=raw)], {'bold':True}, 720, 1280)
        text = self.track.read_text('utf-8-sig').partition('}')[2].strip()
        self.assertEqual(text.replace(r'\N',''), raw)
        self.assertEqual(text.count(r'\N'), 1)

    @unittest.skipUnless(shutil.which('ffmpeg'), 'FFmpeg unavailable')
    def test_real_libass_frame_timing_box_color_and_wrap(self):
        import numpy as np
        row = dict(self.row, text='Xin chào Việt Nam ¿Cómo estás?')
        captions.write_ass(self.track, [row], dict(width=29), 640, 360)
        cmd = ['ffmpeg', '-hide_banner', '-loglevel', 'error', '-f', 'lavfi', '-i',
               'color=white:s=640x360:d=0.5:r=10', '-vf', 'ass=captions.ass',
               '-f', 'rawvideo', '-pix_fmt', 'rgb24', 'pipe:1']
        p = subprocess.run(cmd, cwd=self.root, capture_output=True, timeout=15,
                           creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        if b'No such filter' in p.stderr:
            self.skipTest('FFmpeg built without libass')
        self.assertEqual(p.returncode, 0, p.stderr.decode(errors='replace'))
        frames = np.frombuffer(p.stdout, dtype='uint8').reshape(-1, 360, 640, 3)
        mask = frames[:, :, :, 2] < 200
        self.assertEqual(mask.any(axis=(1, 2)).tolist(), [False, True, True, False, False])
        y, x = np.where(mask[1])
        self.assertAlmostEqual((x.min() + x.max()) / 2, 326, delta=2)
        self.assertAlmostEqual((y.min() + y.max()) / 2, 306, delta=2)
        self.assertGreater(y.max()-y.min(), 46)
        self.assertTrue((mask[1, y.min()+3:y.max()-3, x.min()+3:x.max()-3]).all())
        red, green, blue = frames[1].transpose(2, 0, 1)
        self.assertTrue(((red > 180) & (green > 180) & (blue < 100)).any())
        self.assertAlmostEqual(red[y.min()+3, x.min()+3], 119, delta=6)


if __name__ == '__main__':
    unittest.main()
