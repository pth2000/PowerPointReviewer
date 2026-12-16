"""工程包与历史记录的缓存引用只能指向缓存中的音频。"""

import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from app import paths
from app.documents import package as project_package
from app.project.history import load_session


class PackageValidationTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.cache = self.root / 'audio'
        self.cache.mkdir()
        self.sessions = self.root / 'sessions'
        self.sessions.mkdir()
        for name, value in (('AUDIO_CACHE_DIR', self.cache), ('SESSION_DIR', self.sessions)):
            patcher = patch.object(paths, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = patch.object(paths, 'ensure_runtime_dirs')
        patcher.start()
        self.addCleanup(patcher.stop)
        self.item = {'page': 1, 'text': '测试讲稿', 'cache_key': 'sample', 'cache_ext': 'wav'}
        self.manifest = {'format': project_package.PACKAGE_FORMAT, 'version': 1,
                         'items': [self.item], 'notes': {'1': '测试讲稿'}}

    def package(self, entries=None, manifest=None):
        target = self.root / 'test.pprpkg'
        with zipfile.ZipFile(target, 'w') as archive:
            archive.writestr('manifest.json', json.dumps(
                self.manifest if manifest is None else manifest))
            for name, data in (entries or {}).items():
                archive.writestr(name, data)
        return target

    def test_manifest_rejects_invalid_cache_keys_and_extensions(self):
        for key, ext in (('../outside', 'wav'), ('C:outside', 'wav'),
                         ('sample', '../outside'), ('sample', 'json')):
            with self.subTest(key=key, ext=ext):
                self.item.update(cache_key=key, cache_ext=ext)
                target = self.package({'audio/sample.wav': b'audio'})
                with self.assertRaises(ValueError):
                    project_package.import_package(target)
                self.assertEqual(list(self.cache.iterdir()), [])
                self.assertEqual(list(self.sessions.iterdir()), [])
        self.item.update(cache_key='sample', cache_ext='wav',
                         audio_edit={'base': {'key': '../outside', 'ext': 'wav'}})
        with self.assertRaises(ValueError):
            project_package.import_package(self.package())

    def test_archive_rejects_unsafe_audio_names_before_restoring_any_audio(self):
        for name in ('audio/../outside.wav', 'audio/nested/sample.wav',
                     'audio/sample.wav:stream', 'audio/sample.py', 'audio/C:outside.wav'):
            with self.subTest(name=name):
                target = self.package({'audio/valid.wav': b'audio', name: b'untrusted'})
                with self.assertRaises(ValueError):
                    project_package.import_package(target)
                self.assertEqual(list(self.cache.iterdir()), [])
                self.assertEqual(list(self.sessions.iterdir()), [])

    def test_manifest_reports_invalid_structure(self):
        for manifest in ([], {'format': project_package.PACKAGE_FORMAT, 'items': ['bad']},
                         {'format': project_package.PACKAGE_FORMAT, 'version': 'bad',
                          'items': [self.item]},
                         {'format': project_package.PACKAGE_FORMAT, 'version': 1,
                          'items': [self.item], 'presentation': 'bad'},
                         {'format': project_package.PACKAGE_FORMAT, 'version': 1,
                          'items': [self.item], 'notes': ['bad']},
                         {'format': project_package.PACKAGE_FORMAT, 'version': 1,
                          'items': [self.item], 'generation_profile': 'bad'}):
            with self.subTest(manifest=manifest):
                with self.assertRaises(RuntimeError):
                    project_package.read_manifest(self.package(manifest=manifest))

    def test_history_and_export_reject_audio_outside_cache(self):
        outside = self.root / 'outside.wav'
        outside.write_bytes(b'private content')
        self.item['cache_key'] = '../outside'
        record = self.root / 'history.json'
        record.write_text(json.dumps({'items': [self.item]}), encoding='utf-8')
        with self.assertRaises(ValueError):
            load_session(record, self.cache, lambda *_args: 'fallback')
        with self.assertRaises(ValueError):
            project_package._audio_source('../outside', 'wav', None)

    def test_export_failure_preserves_existing_package(self):
        source = self.cache / 'sample.wav'
        source.write_bytes(b'audio')
        target = self.root / 'saved.pprpkg'
        target.write_bytes(b'previous package')
        with patch.object(zipfile.ZipFile, 'write', side_effect=OSError('disk failure')):
            with self.assertRaises(OSError):
                project_package.export_package(
                    target, items=[self.item], notes={1: '测试讲稿'}, mark='●',
                    source_name='测试', generation_profile={}, speaker='')
        self.assertEqual(target.read_bytes(), b'previous package')
        self.assertEqual(list(self.root.glob('*.tmp')), [])

    def test_failed_audio_restore_removes_partial_file(self):
        def fail_copy(_source, stream, **_kwargs):
            stream.write(b'partial audio')
            raise OSError('disk failure')

        target = self.package({'audio/sample.wav': b'audio'})
        with patch.object(project_package, '_copy_limited', side_effect=fail_copy):
            with self.assertRaises(OSError):
                project_package.import_package(target)
        self.assertEqual(list(self.cache.iterdir()), [])
        self.assertEqual(list(self.sessions.iterdir()), [])

    def test_export_removes_nested_credentials_without_mutating_profile(self):
        profile = {'mode': 'edge', 'options': {
            'voice': 'sample', 'API_KEY': 'demo-key', 'nested': {'Authorization': 'demo-token'}}}
        target = self.root / 'public.pprpkg'
        project_package.export_package(
            target, items=[self.item], notes={1: '测试讲稿'}, mark='●', source_name='测试',
            generation_profile=profile, speaker='', include_audio=False)
        exported = project_package.read_manifest(target)['generation_profile']
        self.assertEqual(exported, {'mode': 'edge', 'options': {'voice': 'sample', 'nested': {}}})
        self.assertEqual(profile['options']['API_KEY'], 'demo-key')
        self.assertEqual(profile['options']['nested']['Authorization'], 'demo-token')

    def test_successful_export_replaces_existing_package_and_round_trips(self):
        (self.cache / 'sample.wav').write_bytes(b'audio')
        target = self.root / 'saved.pprpkg'
        target.write_bytes(b'previous package')
        result = project_package.export_package(
            target, items=[self.item], notes={1: '测试讲稿'}, mark='●',
            source_name='测试', generation_profile={}, speaker='')
        self.assertEqual(result['audio_count'], 1)
        self.assertEqual(project_package.read_manifest(target)['notes'], {'1': '测试讲稿'})
        imported = project_package.import_package(target)
        restored = load_session(imported['record_path'], self.cache, lambda *_args: 'fallback')
        self.assertEqual(restored.project.media_list, [self.cache / 'sample.wav'])
        self.assertEqual(list(self.root.glob('*.tmp')), [])

    def test_oversized_manifest_and_audio_entries_are_rejected_cleanly(self):
        target = self.package({'audio/sample.wav': b'0123456789' * 4})
        with patch.object(project_package, '_MAX_MANIFEST_BYTES', 16):
            with self.assertRaisesRegex(RuntimeError, '过大或已损坏'):
                project_package.read_manifest(target)

        with patch.object(project_package, '_MAX_AUDIO_ENTRY_BYTES', 16):
            with self.assertRaisesRegex(ValueError, '过大或已损坏'):
                project_package.import_package(target)
        self.assertEqual(list(self.cache.iterdir()), [])
        self.assertEqual(list(self.sessions.iterdir()), [])

        with patch.object(project_package, '_MAX_TOTAL_EXTRACT_BYTES', 16):
            with self.assertRaisesRegex(ValueError, '过大或已损坏'):
                project_package.import_package(target)
        self.assertEqual(list(self.cache.iterdir()), [])
        self.assertEqual(list(self.sessions.iterdir()), [])

    def test_safe_presentation_filename_neutralizes_windows_reserved_names(self):
        from app.audio import segments as segment_audio

        for raw in ('CON', 'con.pptx', 'CON.v2.pptx', 'PRN', 'AUX', 'nul.ppt', 'nul .a.ppt',
                    'COM1', 'lpt9.pptx', 'LPT1.backup.pptx', '  ...  ', ''):
            with self.subTest(raw=raw):
                self.assertEqual(project_package._safe_presentation_filename(raw, '.pptx'), 'presentation.pptx')
        self.assertEqual(project_package._safe_presentation_filename('产品汇报:2026?.pptx', '.pptx'), '产品汇报_2026_.pptx')
        for reserved in ('CON', 'nul', 'COM1', 'lpt9'):
            with self.subTest(reserved=reserved):
                with self.assertRaises(ValueError):
                    segment_audio.cache_path(self.cache, {'key': reserved, 'ext': 'wav'})

    def test_import_package_validates_legacy_ppt_spoofed_size_and_sanitizes_profile(self):
        # 1) 旧版清单声明了缺失的 presentation.entry 时，应直接报 ValueError 且不残留空目录。
        missing_ppt_manifest = {
            'format': project_package.PACKAGE_FORMAT,
            'version': 1,
            'items': [self.item],
            'notes': {'1': '测试讲稿'},
            'presentation': {'entry': 'presentation/document.pptx', 'sha256': 'a' * 64, 'name': 'deck.pptx'},
        }
        with self.assertRaisesRegex(ValueError, '缺失'):
            project_package.import_package(self.package(manifest=missing_ppt_manifest))
        self.assertEqual(list(self.sessions.iterdir()), [])

        # 2) 伪造非零 file_size 但实际解压为 0 字节的音频应跳过，且导入后清单中的密钥与 media 路径被清理。
        dirty_manifest = {
            'format': project_package.PACKAGE_FORMAT,
            'version': 1,
            'items': [{**self.item, 'media': 'C:/evil/secret.wav'}],
            'notes': {'1': '测试讲稿'},
            'generation_profile': {
                'mode': 'qwen_clone',
                'options': {'voice': 'demo', 'api_key': 'secret-key', 'nested': {'token': 'secret-tok'}},
            },
        }
        target = self.root / 'spoofed.pprpkg'
        with zipfile.ZipFile(target, 'w') as archive:
            archive.writestr('manifest.json', json.dumps(dirty_manifest))
            info = zipfile.ZipInfo('audio/sample.wav')
            archive.writestr(info, b'')
        # 篡改 ZipInfo 的伪造 file_size 并测试实际写入字节检查。
        orig_infolist = zipfile.ZipFile.infolist

        def spoof_infolist(zf):
            entries = orig_infolist(zf)
            for item in entries:
                if item.filename == 'audio/sample.wav':
                    item.file_size = 128
            return entries

        with patch.object(zipfile.ZipFile, 'infolist', spoof_infolist):
            imported = project_package.import_package(target)
        self.assertEqual(imported['restored'], 0)
        self.assertFalse((self.cache / 'sample.wav').exists())
        record = json.loads(Path(imported['record_path']).read_text(encoding='utf-8'))
        self.assertEqual(record['generation_profile'],
                         {'mode': 'qwen_clone', 'options': {'voice': 'demo', 'nested': {}}})
        self.assertNotIn('media', record['items'][0])


if __name__ == '__main__':
    unittest.main()
