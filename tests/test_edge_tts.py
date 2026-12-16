"""Edge 上游传输、参数传递与错误报告回归。"""

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from aiohttp import WSServerHandshakeError

from app import paths
from engines import edge_tts as engine


class EdgeTransportTests(unittest.TestCase):
    def test_save_preserves_upstream_endpoint_and_voice_parameters(self):
        import edge_tts.communicate as transport

        endpoint = 'wss://example.invalid/upstream-synthesis'

        def communicate(*args, **kwargs):
            self.assertEqual(transport.WSS_URL, endpoint)
            self.assertEqual(args, ('测试文字', 'zh-CN-XiaoxiaoNeural'))
            self.assertEqual(kwargs, {'rate': '+10%', 'volume': '-25%', 'pitch': '+3Hz'})
            return SimpleNamespace(save=save)

        save = AsyncMock()
        with patch.object(transport, 'WSS_URL', endpoint), \
             patch('edge_tts.Communicate', side_effect=communicate):
            engine.save('测试文字', 'test.mp3', voice='zh-CN-XiaoxiaoNeural', rate=220, volume=.75, pitch=3)
        save.assert_awaited_once_with('test.mp3')

    def test_403_has_readable_message_and_preserves_original_error(self):
        error = WSServerHandshakeError(None, (), status=403, message='Invalid response status')
        with patch('edge_tts.Communicate',
                   return_value=SimpleNamespace(save=AsyncMock(side_effect=error))):
            with self.assertRaisesRegex(RuntimeError, 'Edge.*403') as raised:
                engine.save('测试', 'test.mp3', voice='zh-CN-XiaoxiaoNeural')
        self.assertIs(raised.exception.__cause__, error)

    def test_other_handshake_errors_are_not_misreported_as_403(self):
        error = WSServerHandshakeError(None, (), status=503, message='Service unavailable')
        with patch('edge_tts.Communicate',
                   return_value=SimpleNamespace(save=AsyncMock(side_effect=error))):
            with self.assertRaises(WSServerHandshakeError) as raised:
                engine.save('测试', 'test.mp3', voice='zh-CN-XiaoxiaoNeural')
        self.assertIs(raised.exception, error)

    def test_force_refresh_updates_atomically_and_preserves_catalog_on_errors(self):
        original = {'zh-CN': ['zh-CN-XiaoxiaoNeural']}
        with patch.object(engine, '_CATALOG', original):
            with patch.object(engine, '_fetch_catalog_from_network', side_effect=TimeoutError('timeout')):
                with self.assertRaises(TimeoutError):
                    engine.load_catalog(force_refresh=True)
            self.assertIs(engine._CATALOG, original)

            with patch.object(engine, '_fetch_catalog_from_network', return_value={}):
                with self.assertRaisesRegex(RuntimeError, '保留当前音色目录'):
                    engine.load_catalog(force_refresh=True)
            self.assertIs(engine._CATALOG, original)

        with tempfile.TemporaryDirectory() as folder:
            cache_path = Path(folder) / 'edge_voices.json'
            cache_path.write_text(json.dumps(original), encoding='utf-8')
            refreshed = {'zh-CN': ['zh-CN-YunxiNeural'], 'en-US': ['en-US-AriaNeural']}

            with patch.object(paths, 'EDGE_VOICE_CACHE', cache_path), \
                 patch.object(engine, '_CATALOG', dict(original)), \
                 patch.object(engine, '_fetch_catalog_from_network', return_value=refreshed):
                self.assertEqual(engine.load_catalog(force_refresh=True), refreshed)
                self.assertEqual(json.loads(cache_path.read_text(encoding='utf-8')), refreshed)
                self.assertEqual(list(Path(folder).glob('*.tmp')), [])

            with patch.object(paths, 'EDGE_VOICE_CACHE', cache_path), \
                 patch.object(engine, '_CATALOG', refreshed), \
                 patch.object(engine, '_fetch_catalog_from_network', return_value={'ja-JP': ['ja-JP-NanamiNeural']}), \
                 patch.object(Path, 'replace', side_effect=OSError('disk full')):
                with self.assertRaises(OSError):
                    engine.load_catalog(force_refresh=True)
                self.assertEqual(json.loads(cache_path.read_text(encoding='utf-8')), refreshed)
                self.assertEqual(list(Path(folder).glob('*.tmp')), [])

    def test_load_catalog_rejects_corrupt_schema_and_fallback_never_clobbers_existing(self):
        with tempfile.TemporaryDirectory() as folder:
            cache_path = Path(folder) / 'edge_voices.json'
            for bad in ('["not-a-dict"]', '{"zh-CN": "not-a-list"}', '{"zh-CN": [123]}', '{bad json'):
                with self.subTest(bad=bad):
                    cache_path.write_text(bad, encoding='utf-8')
                    self.assertIsNone(engine._load_catalog_file(cache_path))

            populated = {'zh-CN': ['zh-CN-YunxiNeural']}

            def fail_after_concurrent_populate():
                engine._CATALOG = populated
                raise TimeoutError('network down')

            with patch.object(paths, 'EDGE_VOICE_CACHE', cache_path), \
                 patch.object(engine, 'SEED_CATALOG_PATH', Path(folder) / 'missing_seed.json'), \
                 patch.object(engine, '_CATALOG', None), \
                 patch.object(engine, '_fetch_catalog_from_network', side_effect=fail_after_concurrent_populate):
                cache_path.unlink(missing_ok=True)
                result = engine.load_catalog(force_refresh=False)
                self.assertIs(result, populated)
                self.assertIs(engine._CATALOG, populated)


if __name__ == '__main__':
    unittest.main()
