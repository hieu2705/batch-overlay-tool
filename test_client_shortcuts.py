"""Offline shortcut identification, migration, and upgrade compatibility."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import client_shortcuts as client
import updater
import windows_links as links


class LocalShortcutTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.programs = self.root / 'Programs'
        self.desktop = self.root / 'Desktop'
        self.menu = self.root / 'Start Menu'
        for folder in (self.desktop, self.menu / 'Programs' / 'Startup'):
            folder.mkdir(parents=True)
        self.new = self.build('5.28')
        self.old = self.build('5.9')

    def build(self, version, name=None):
        base = self.programs / (name or ('BatchOverlayTool_v' + version)) / 'BatchOverlayTool'
        (base / '_internal').mkdir(parents=True)
        (base / 'ffmpeg/bin').mkdir(parents=True)
        for item in ('ffmpeg.exe', 'ffprobe.exe'):
            (base / 'ffmpeg/bin' / item).touch()
        (base / 'HUONG_DAN.txt').write_text(
            f'BATCH OVERLAY TOOL v{version} CHO WINDOWS 64 BIT\n', encoding='utf-8')
        exe = base / client.EXE
        exe.write_bytes(b'fixture' + version.encode())
        return exe

    def scan(self):
        return client.migrate_shortcuts(self.new, '5.28', programs=self.programs,
                                        desktop=self.desktop, start_menu=self.menu)

    def test_version_evidence_and_unknown_portable(self):
        version = lambda exe: client._installed_version(exe, self.programs)
        self.assertEqual(version(self.old), '5.9')
        self.assertIsNone(version(self.build('5.29', 'BatchOverlayTool_v5.14')))
        portable = self.build('5.25', 'Portable')
        self.assertIsNone(version(portable))
        with patch.dict(client._PUBLISHED, {updater.file_digest(self.old): '5.29'}):
            self.assertIsNone(version(self.old))
        guide = portable.parent / 'HUONG_DAN.txt'
        guide.unlink()
        self.assertIsNone(version(portable))
        with patch.dict(client._PUBLISHED, {updater.file_digest(portable): '5.25'}):
            self.assertEqual(version(portable), '5.25')
        self.assertIsNone(version(self.root / 'BatchOverlayTool.exe'))

    @unittest.skipUnless(os.name == 'nt', 'Windows Shell links only')
    def test_moves_older_links_preserves_names_and_skips_startup(self):
        renamed = self.desktop / 'Ảnh kể chuyện.lnk'
        nested = self.menu / 'Programs' / 'Công cụ.lnk'
        cases = {renamed: self.old, nested: self.build('5.27', 'BatchOverlayTool_v5.27_copy'),
                 self.desktop / 'current.lnk': self.new, self.desktop / 'later.lnk': self.build('5.28.1'),
                 self.desktop / 'previous-version.lnk': self.old,
                 self.menu / 'Programs/Startup/do not change.lnk': self.old}
        for path, target in cases.items():
            links.redirect(path, None, target, None)
        before = {path: path.read_bytes() for path in cases}
        result = self.scan()
        self.assertEqual((result['found'], result['updated'], result['failed']), (2, 2, 0))
        for path in cases:
            if path in (renamed, nested):
                self.assertEqual(links.read_target(path), self.new)
                copy = Path(result['backup']) / ('Desktop' if path == renamed else 'StartMenu')
                copy /= path.relative_to(self.desktop if path == renamed else self.menu)
                self.assertEqual(copy.read_bytes(), before[path])
            else:
                self.assertEqual(path.read_bytes(), before[path])
        self.assertEqual(self.scan()['updated'], 0)

    @unittest.skipUnless(os.name == 'nt', 'Windows Shell links only')
    def test_unwritable_backup_leaves_original_link_alone(self):
        path = self.desktop / 'Old.lnk'
        links.redirect(path, None, self.old, None)
        original = path.read_bytes()
        (self.root / 'BatchOverlayTool').write_bytes(b'blocked')
        result = self.scan()
        self.assertEqual((result['failed'], result['updated']), (1, 0))
        self.assertEqual(path.read_bytes(), original)
        self.assertEqual(list(self.desktop.iterdir()), [path])

    @unittest.skipUnless(os.name == 'nt', 'Windows Shell links only')
    def test_existing_update_switch_and_changed_target(self):
        path = self.desktop / 'Batch Overlay Tool.lnk'
        updater.switch_shortcut(self.old, self.old, desktop=self.desktop)
        self.assertEqual(links.read_target(path), self.old)
        updater.switch_shortcut(self.old, self.new, desktop=self.desktop)
        self.assertEqual(links.read_target(path), self.new)
        self.assertEqual(links.read_target(self.new.parent / 'previous-version.lnk'), self.old)
        self.assertFalse(links.redirect(path, self.old, self.new, self.root / 'stale.lnk'))

    @unittest.skipUnless(os.name == 'nt', 'Windows Shell links only')
    def test_missing_target_or_unrelated_app_untouched(self):
        unknown = self.root / client.EXE
        unknown.touch()
        a = self.desktop / 'Batch Overlay Tool.lnk'
        b = self.desktop / 'Other.lnk'
        links.redirect(a, None, unknown, None)
        links.redirect(b, None, self.old, None)
        self.old.unlink()
        before = a.read_bytes(), b.read_bytes()
        self.assertFalse(self.scan()['updated'])
        self.assertEqual(before, (a.read_bytes(), b.read_bytes()))
