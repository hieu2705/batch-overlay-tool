"""Offline tests for the source tab's full-frame effect controls."""
from copy import deepcopy
from pathlib import Path
import tempfile
import unittest

import story_batch as batch
import story_effects as fx
import story_render as engine


class OverlayTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.a = self.root/'Tuyết rơi.mp4'
        self.b = self.root/'Sẵn 2.MOV'
        self.a.touch()
        self.b.touch()
        self.state = batch.session()
        self.state['jobs'] = [batch.job() for _ in range(3)]
        self.projects = [job['project'] for job in self.state['jobs']]
        self.current, self.other, self.third = self.projects
        for i, p in enumerate(self.projects, 1):
            p['source'] = f'{i:03}.mp4'
            p['layers'][0]['path'] = f'{i}.jpg'
            p['layers'][2]['path'] = f'{i}-góc.png'
            p['subtitles']['cues'] = [dict(start=0, end=1, text=str(i))]
            p['volume'] = 40 + i

    def test_add_replace_move_clear_without_editing_custom_layers(self):
        p = self.current
        p['layers'].append(engine.new_layer('effect', 'Khác', scale=25))
        initial = deepcopy(p)
        idx = fx.set_effect(p, self.a)
        layer = p['layers'][idx]
        self.assertEqual((layer['x'], layer['y'], layer['fit'], layer['scale'], layer['key']),
                         (50, 50, 'cover', 100, '#00FF00'))
        self.assertEqual((layer['start'],layer['end'],layer['offset']), (0,0,0))
        layer.update(x=31, start=3, tolerance=12, opacity=47)
        p['layers'].insert(2,p['layers'].pop())
        self.assertEqual(fx.set_effect(p, self.b, green=False), 2)
        self.assertEqual((layer['key'],layer['path'],layer['x'],layer['start'],layer['opacity']),
                         ('',str(self.b),31,3,47))
        fx.remove_effect(p)
        fx.remove_effect(p)
        self.assertEqual(p,initial)

    def test_shared_overlay_and_settings_roundtrip(self):
        previous = deepcopy(self.projects)
        fx.set_effect(self.current,self.a)
        fx.set_effect(self.other,self.b)
        self.current['layers'][-1].update(tolerance=20,softness=6,angle=12)
        fx.share_effect(self.state)
        fx.share_effect(self.state)
        path = self.root/'lưu.story.json'
        batch.save_session(self.state,path)
        data=batch.read_session(path)
        for item, before in zip(data['jobs'], previous):
            p=item['project']
            self.assertEqual(p['layers'][-1],self.current['layers'][-1])
            fx.remove_effect(p)
            self.assertEqual(p,before)
        self.other['layers'][-1]['x'] = 11
        self.assertEqual(self.current['layers'][-1]['x'],50)

    def test_nonexistent_file_and_exhausted_limit_do_not_partially_update_queue(self):
        with self.assertRaises(ValueError):
            fx.set_effect(self.current,self.root/'lost.mp4')
        self.assertIsNone(fx.find_effect(self.current))
        fx.set_effect(self.current,self.a)
        self.third['layers'].extend(engine.new_layer('effect',str(n)) for n in range(engine.MAX_LAYERS-4))
        before=deepcopy(self.state)
        with self.assertRaises(ValueError):
            fx.share_effect(self.state)
        self.assertEqual(self.state,before)

    def test_sharing_preserves_existing_motion_used_on_destination_photo(self):
        fx.set_effect(self.current, self.a)
        name = self.current['layers'][0]['motion']
        self.current['layers'][-1]['motion'] = name
        old = next(m for m in self.other['motions'] if m['name']==name)
        old['rotation'][1][1]=1.5
        count=len(self.other['motions'])
        fx.share_effect(self.state)
        fx.share_effect(self.state)
        self.assertEqual(self.other['layers'][0]['motion'],name)
        self.assertNotEqual(self.other['layers'][-1]['motion'],name)
        self.assertEqual(len(self.other['motions']),count+1)
        batch.validate_session(self.state)

    def test_effect_selected_before_scan_is_carried_to_each_job(self):
        fx.set_effect(self.current, self.a)
        jobs=batch.from_pairs([dict(source=f'{i}.mp4',image=f'{i}.png',number=i,
                                    subtitle='',error='') for i in (1,2)],self.current)
        for item in jobs:
            self.assertEqual(item['project']['layers'][-1]['path'],str(self.a))
        self.assertIsNot(jobs[0]['project']['layers'][-1],jobs[1]['project']['layers'][-1])


if __name__=='__main__':
    unittest.main()
