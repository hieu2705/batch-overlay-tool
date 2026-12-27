"""Only synthetic directory entries, with no video content or user settings."""
from pathlib import Path
import tempfile
import unittest

from story_pairs import scan_pairs


class PairTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.v, self.i, self.s = [Path(tmp.name) / folder for folder in ('nguồn', 'ảnh', 'sub')]
        for d in (self.v, self.i, self.s):
            d.mkdir()

    def files(self, folder, *names):
        for name in names:
            (folder / name).touch()

    def test_numeric_order_zero_padding_and_gaps(self):
        self.files(self.v, '010.MOV', '002.mp4', '001.mp4', '000.webm')
        self.files(self.i, '10.jpeg', '1.JPG', '00.bmp', '3.png', '1.txt')
        rows = scan_pairs(str(self.v), str(self.i))
        self.assertEqual([r['number'] for r in rows], [0, 1, 2, 10])
        self.assertEqual([Path(r['image']).name for r in rows], ['00.bmp', '1.JPG', '', '10.jpeg'])
        self.assertIn('Thiếu ảnh', rows[2]['error'])
        self.assertTrue(all(Path(r['source']).is_absolute() and r['subtitle'] == '' for r in rows))
        self.assertFalse(any(rows[n]['error'] for n in (0, 1, 3)))

    def test_prefix_suffix_and_technical_numbers(self):
        self.files(self.v, 'Tập 03 (1080p) 30fps.mkv', 'Video004 4K.mp4', '5 trailer.M4V')
        self.files(self.i, 'Ảnh3.webp', 'pic_4_1920x1080.PNG', '005extra.TIFF', '._003.png')
        rows = scan_pairs(self.v, self.i)
        self.assertEqual([r['number'] for r in rows], [3, 4, 5])
        self.assertTrue(all(not r['error'] for r in rows))

    def test_no_index_fallback_or_ambiguous_names(self):
        self.files(self.v, '001.MP4', 'clip.mp4', 'clip 3_6.mp4', '720p.avi', 'HD 4K.mp4')
        self.files(self.i, 'ảnh 1-2.png', '11.webp', 'clip.png')
        (self.i / '1.jpeg').mkdir()
        rows = scan_pairs(self.v, self.i)
        self.assertEqual([r['number'] for r in rows], [1, None, None, None, None])
        self.assertTrue(all(r['error'] and not r['image'] for r in rows))

    def test_leading_id_beats_numbers_in_each_title_and_matches_pt_subs(self):
        self.files(self.v, '003 - Año 2024 y $7,000.mp4', '001 - 2 nhà và 6 triệu.MP4',
                   '002_001 phần 5 (1080p).mkv', '010-2.mov')
        self.files(self.i, '1-2.png', '02.jpg', '003_1999 ảnh 4.jpg', '10.webp')
        self.files(self.s, '001 - 2 nhà và 6 triệu.pt.srt', '2 - 8 câu.vtt',
                   '003 - Año 2024 y $7,000.pt-BR.SRT', '010-2.srt')
        rows = scan_pairs(self.v, self.i, self.s)
        self.assertEqual([r['number'] for r in rows], [1, 2, 3, 10])
        self.assertEqual([Path(r['image']).name for r in rows],
                         ['1-2.png', '02.jpg', '003_1999 ảnh 4.jpg', '10.webp'])
        self.assertEqual([Path(r['subtitle']).name for r in rows],
                         ['001 - 2 nhà và 6 triệu.pt.srt', '2 - 8 câu.vtt',
                          '003 - Año 2024 y $7,000.pt-BR.SRT', '010-2.srt'])
        self.assertFalse(any(r['error'] for r in rows))

    def test_prefer_matching_title_with_language_but_do_not_guess_language(self):
        self.files(self.v, '001 - Tập 2024.mp4')
        self.files(self.i, '1.jpg')
        self.files(self.s, '001 - Tập 2024.pt.srt', '1 - Tập 2022.srt')
        def first():
            return scan_pairs(self.v, self.i, self.s)[0]
        self.assertEqual(Path(first()['subtitle']).name, '001 - Tập 2024.pt.srt')
        self.files(self.s, '001 - Tập 2024.es.srt')
        self.assertIn('Trùng phụ đề', first()['error'])
        self.files(self.s, '001 - Tập 2024.srt')
        self.assertEqual(Path(first()['subtitle']).name, '001 - Tập 2024.srt')

    def test_duplicate_prefix_and_missing_image_do_not_fall_back_to_title(self):
        self.files(self.v, '01 - 12.mkv', '1 - 13.mp4', '002 - 15.mp4', '003 - 17.mkv')
        self.files(self.i, '1.png', '15.jpg', '03 - 7.jpg', '3 - 8.jpg')
        rows = scan_pairs(self.v, self.i)
        self.assertEqual([r['number'] for r in rows], [1, 1, 2, 3])
        self.assertTrue(all('Trùng số video' in r['error'] for r in rows[:2]))
        self.assertIn('Thiếu ảnh số 2', rows[2]['error'])
        self.assertIn('Trùng ảnh số 3', rows[3]['error'])
        self.assertFalse(any(r['image'] for r in rows))

    def test_duplicates_only_block_affected_rows(self):
        self.files(self.v, '001.mp4', 'clip 1.MOV', '002.mp4', '003.mp4')
        self.files(self.i, '1.png', '02.webp', '2.JPG', '03.jpg')
        rows = scan_pairs(self.v, self.i)
        self.assertEqual([r['number'] for r in rows], [1, 1, 2, 3])
        self.assertTrue(all('Trùng' in r['error'] and not r['image'] for r in rows[:3]))
        self.assertEqual(rows[3]['error'], '')

    def test_captions_prefer_unique_stem_then_matching_number(self):
        self.files(self.v, 'Tập 01.MP4', '2.mp4', '03.mov', '4.webm', '5.avi')
        self.files(self.i, *(f'{i}.jpg' for i in range(1, 6)))
        self.files(self.s, 'tập 01.srt', '1.vtt', 'sub002.ass', '03.ssa', '05.srt', '005.vtt')
        rows = scan_pairs(self.v, self.i, self.s)
        self.assertEqual([Path(r['subtitle']).name for r in rows],
                         ['tập 01.srt', 'sub002.ass', '03.ssa', '', ''])
        self.assertTrue(all(not r['error'] for r in rows[:3]))
        self.assertIn('Thiếu phụ đề', rows[3]['error'])
        self.assertIn('Trùng phụ đề', rows[4]['error'])
        self.files(self.s, 'Tập 01.vtt')
        self.assertIn('Trùng phụ đề', scan_pairs(self.v, self.i, self.s)[0]['error'])

    def test_empty_folder_and_missing_directories(self):
        self.assertEqual(scan_pairs(self.v, self.i), [])
        for args in [('', self.i), (self.v, ''), (self.v, self.i, self.s / 'absent')]:
            with self.subTest(args=args), self.assertRaises(ValueError):
                scan_pairs(*args)


if __name__ == '__main__':
    unittest.main()
