"""Offline update tests with ephemeral signing keys and a private download folder."""
import hashlib
import io
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch
import zipfile

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

import updater


class UpdateTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.cancel = threading.Event()
        self.key = Ed25519PrivateKey.generate()
        public = self.key.public_key().public_bytes_raw().hex()
        self.source = Mock(side_effect=AssertionError('Unexpected network request'))
        for override in (patch.dict(os.environ, LOCALAPPDATA=tmp.name),
                         patch.object(updater, 'PUBLIC_KEY_HEX', public),
                         patch.object(updater, 'CURRENT_VERSION', '5.16'),
                         patch.object(updater, '_open', self.source)):
            override.start()
            self.addCleanup(override.stop)

    def manifest(self, data=b'package', **changes):
        payload = dict(version='5.17', sha256=hashlib.sha256(data).hexdigest(),
                       size=len(data), notes='Cập nhật thử')
        payload.update(changes)
        payload['signature'] = self.key.sign(updater.signed_bytes(payload)).hex()
        return json.dumps(payload).encode()

    def test_signed_version_comparison(self):
        for version, newer in [('5.9', False), ('5.16.0', False), ('5.16.1', True), ('6.0', True)]:
            release = updater.parse_manifest(self.manifest(version=version))
            self.assertEqual(release.is_newer, newer)
            if not newer:
                with self.assertRaises(ValueError):
                    updater.download_release(release, self.cancel, Mock())
        self.source.assert_not_called()

    def test_modified_or_malformed_manifest_is_rejected(self):
        for data in (self.manifest().replace(b'5.17', b'5.18'), b'not json', b'{}',
                     self.manifest(size=-1), self.manifest(version='5.x'),
                     self.manifest(sha256='invalid')):
            with self.subTest(data=data[:60]), self.assertRaises(ValueError):
                updater.parse_manifest(data)

    def test_download_checks_content_and_reports_progress(self):
        data = b'abc' * 200000
        self.source.side_effect = [io.BytesIO(self.manifest(data)), io.BytesIO(data)]
        release = updater.check_release(self.cancel)
        self.source.assert_called_once_with(f'{updater.RELEASES}/latest/download/update.json')
        progress = Mock()
        archive = updater.download_release(release, self.cancel, progress)
        self.source.assert_called_with(f'{updater.RELEASES}/download/v5.17/{updater.ASSET}')
        self.assertEqual(archive.read_bytes(), data)
        self.assertEqual(progress.call_args.args, (len(data), len(data)))
        self.assertEqual(updater.download_release(release, self.cancel, progress), archive)
        self.assertEqual(self.source.call_count, 2)

    def test_wrong_digest_or_length_leaves_no_archive(self):
        release = updater.parse_manifest(self.manifest())
        for body in (b'packagE', b'pack', b'package!'):
            self.source.side_effect = lambda url: io.BytesIO(body)
            with self.subTest(body=body), self.assertRaises(ValueError):
                updater.download_release(release, self.cancel, Mock())
            self.assertFalse(any(p.is_file() for p in self.root.rglob('*')))

    def test_cancel_in_progress_discards_partial_file(self):
        data = b'x' * (updater.CHUNK + 1)
        release = updater.parse_manifest(self.manifest(data))
        self.source.side_effect = lambda url: io.BytesIO(data)
        with self.assertRaises(updater.UpdateCancelled):
            updater.download_release(release, self.cancel, lambda done, total: self.cancel.set())
        self.assertFalse(any(p.is_file() for p in self.root.rglob('*')))

    def make_package(self, extra=None):
        archive = self.root / 'release.zip'
        with zipfile.ZipFile(archive, 'w') as package:
            for name in ('BatchOverlayTool.exe', '_internal/python312.dll',
                         'ffmpeg/bin/ffmpeg.exe', 'ffmpeg/bin/ffprobe.exe',
                         'ffmpeg/bin/ffmpeg-gpu.exe', extra):
                if name:
                    package.writestr('BatchOverlayTool/' + name, b'test')
        return updater.parse_manifest(self.manifest(archive.read_bytes())), archive

    def test_stage_rejects_unsafe_files_and_modified_archive_before_launch(self):
        for extra in ('_internal/../../escape.txt', 'batch_overlay_tool_config.json',
                      'batch_overlay_tool_presets.json', 'batch_overlay_story.json', None):
            release, archive = self.make_package(extra)
            if extra is None:
                archive.write_bytes(archive.read_bytes().replace(b'test', b'fake', 1))
            with self.subTest(extra=extra), patch.object(updater, '_self_test') as run:
                with self.assertRaises(ValueError):
                    updater.stage_release(release, archive, self.cancel, Mock())
                run.assert_not_called()
                self.assertEqual([p for p in self.root.rglob('*') if p.is_file()], [archive])

    def test_local_story_and_original_settings_follow_upgrade(self):
        old, new = self.root / 'old', self.root / 'new'
        old.mkdir()
        new.mkdir()
        files = ('batch_overlay_tool_config.json', 'batch_overlay_tool_presets.json',
                 'batch_overlay_story.json', 'batch_overlay_story_recovered.json',
                 'batch_overlay_story_queue.json', 'batch_overlay_story_queue_recovered.json')
        for name in files:
            (old/name).write_text(name, encoding='utf-8')
        (old/'private.story.json').touch()
        with patch.object(updater, 'switch_shortcut'), patch.object(updater.subprocess, 'Popen'):
            updater.activate(old, new/'BatchOverlayTool.exe')
        self.assertEqual(set(p.name for p in new.iterdir()), set(files))
        for name in files:
            self.assertEqual((old/name).read_bytes(), (new/name).read_bytes())

    def test_stage_only_activates_tested_files_and_keeps_previous_install(self):
        release, archive = self.make_package()
        with patch.object(updater, '_self_test', side_effect=RuntimeError('Failed self-test')):
            with self.assertRaises(RuntimeError):
                updater.stage_release(release, archive, self.cancel, Mock())
        self.assertFalse(list(self.root.rglob('*.exe')))
        with patch.object(updater, '_self_test'):
            first = updater.stage_release(release, archive, self.cancel, Mock())
            first.write_bytes(b'original')
            second = updater.stage_release(release, archive, self.cancel, Mock())
        self.assertEqual(first.read_bytes(), b'original')
        self.assertEqual(second.read_bytes(), b'test')


if __name__ == '__main__':
    unittest.main()
