"""Synthetic Motion fixtures and preview/render agreement checks."""
import array
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from premiere_motion import Motion, builtin_motions, load_motions


def _fixture(keys, *, duration=12, angle=0, centre='.5:.5'):
    base = 254_016_000_000
    start = 82 * base
    frames = ';'.join(f'{start + round(t*base)},{v},0,0' for t, v in keys)
    return f"""<PremiereData>
        <TreeItem><TreeItemBase><Name>Thử nghiệm</Name><Data ObjectRef="group"/></TreeItemBase></TreeItem>
        <FilterPresetItem ObjectID="group"><FilterPresets>
          <FilterPreset ObjectRef="preset"/>
        </FilterPresets></FilterPresetItem>
        <FilterPreset ObjectID="preset">
          <FilterMatchName>AE.ADBE Motion</FilterMatchName><Component ObjectRef="transform"/>
          <AnchorInPoint>{start}</AnchorInPoint><AnchorOutPoint>{start + duration*base}</AnchorOutPoint>
        </FilterPreset>
        <VideoFilterComponent ObjectID="transform">
          <MatchName>AE.ADBE Motion</MatchName><Component><Params>
            <Param ObjectRef="size"/><Param ObjectRef="angle"/><Param ObjectRef="centre"/>
          </Params></Component>
        </VideoFilterComponent>
        <VideoComponentParam ObjectID="angle"><Name>Rotation</Name>
          <StartKeyframe>0,{angle},0,0</StartKeyframe><CurrentValue>0</CurrentValue>
        </VideoComponentParam>
        <VideoComponentParam ObjectID="size"><Name>Scale</Name><IsTimeVarying>true</IsTimeVarying>
          <Keyframes>{frames}</Keyframes>
        </VideoComponentParam>
        <PointComponentParam ObjectID="centre"><Name>Position</Name>
          <StartKeyframe>0,{centre}</StartKeyframe>
        </PointComponentParam>
    </PremiereData>"""


class MotionTests(unittest.TestCase):
    def read(self, xml):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'thử.prfpset'
            path.write_text(xml, encoding='utf-8-sig')
            return load_motions(path)

    def test_recurrent_motion_ignores_keys_beyond_clip(self):
        frames = [(2*i, 80 + (i % 2)*40) for i in range(51)] + [(102, 350)]
        motion, = self.read(_fixture(frames, duration=99, angle=-7))
        self.assertEqual(motion.name, 'Thử nghiệm')
        self.assertEqual(motion.duration, 99)
        self.assertEqual(len(motion.scale), 3)
        self.assertEqual(motion.at(0), (.8, -7))
        self.assertEqual(motion.at(1), (1., -7))
        self.assertEqual(motion.at(102), (1.2, -7))
        self.assertLess(len(motion.expressions('T')[0]), 100)

    def test_interpolates_at_trim_points_and_loops(self):
        motion, = self.read(_fixture([(-1, 80), (1, 120), (3, 150), (5, 110)], duration=4))
        self.assertEqual(motion.at(0), (1., 0))
        self.assertAlmostEqual(motion.at(2)[0], 1.35)
        self.assertAlmostEqual(motion.at(3.5)[0], 1.4)
        self.assertEqual(motion.at(4.5), motion.at(.5))

    def test_rejects_bad_xml_broken_links_unknown_filters_and_unsupported_motion(self):
        xml = _fixture([(0, 80), (1, 140)])
        bad = ('<broken>', '<!DOCTYPE x [<!ENTITY x "bad">]>' + xml,
               xml.replace('AE.ADBE Motion', 'Unsupported'),
               xml.replace('ObjectRef="angle"', 'ObjectRef="missing"'),
               xml.replace('.5:.5', '.4:.5'), xml.replace(',80,0,0', ',80,1,0'),
               _fixture([(0, 100), (0, 130)]), _fixture([(0, 'NaN')]))
        for index, text in enumerate(bad):
            with self.subTest(index=index), self.assertRaises(ValueError):
                self.read(text)

    def test_project_motion_only_accepts_numeric_frames(self):
        for motion in builtin_motions():
            self.assertEqual(Motion.from_dict(json.loads(json.dumps(motion.to_dict()))), motion)
        data = builtin_motions()[0].to_dict()
        for change in [dict(scale=[[0, 'cos(t)']]), dict(rotation=[[0, False]]),
                       dict(scale=[[0, 1], [0, 2]]), dict(duration=float('inf')),
                       dict(rotation=[[0, float('nan')]]), dict(expression='T')]:
            with self.subTest(change=change), self.assertRaises(ValueError):
                Motion.from_dict({**data, **change})

    @unittest.skipUnless(shutil.which('ffmpeg'), 'FFmpeg is not on PATH')
    def test_ffmpeg_and_preview_match(self):
        motions = builtin_motions() + self.read(_fixture([(1, 110), (3, 160), (4, 170)], angle=-4))
        for motion in motions:
            # Exercise libavfilter's expression evaluator, sampling both channels as numbers.
            scale, angle = motion.expressions('t*2')
            raw = subprocess.check_output(
                ['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i',
                 f"aevalsrc=exprs='{scale}|{angle}':s=128:d=8", '-f', 'f64le', '-'],
                timeout=10, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
            values = array.array('d', raw)
            if sys.byteorder != 'little':
                values.byteswap()
            self.assertEqual(len(values), 2*128*8)
            for i in range(128*8):
                a, b = motion.at(i / 64)
                self.assertAlmostEqual(values[2*i], a)
                self.assertAlmostEqual(values[2*i+1], b)


if __name__ == '__main__':
    unittest.main()
