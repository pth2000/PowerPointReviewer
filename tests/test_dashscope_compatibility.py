"""离线验证应用使用的真实 SDK 接口、请求参数与合成回调。"""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import dashscope
from dashscope.api_entities.dashscope_response import DashScopeAPIResponse
from dashscope.audio.tts_v2 import ResultCallback, SpeechSynthesizer
from dashscope.utils.oss_utils import OssUtils

from engines import bailian, qwen_clone


class DashScopeCompatibilityTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)

    def test_bailian_request_and_callback_use_the_real_sdk(self):
        target = self.root / '配音.wav'
        observed = {}

        def synthesize(synthesizer, text):
            observed['text'] = text
            observed['headers'] = synthesizer.request.get_websocket_headers(None, None)
            observed['request'] = json.loads(synthesizer.request.get_start_request())
            observed['url'] = synthesizer.url
            self.assertIsInstance(synthesizer.callback, ResultCallback)
            synthesizer.callback.on_open()
            synthesizer.callback.on_data(b'RIFFtest-audio')
            synthesizer.callback.on_complete()
            self.assertIsNone(synthesizer.callback.file)
            self.assertTrue(synthesizer.callback.done_event.is_set())
            synthesizer.callback.on_close()

        with patch.object(SpeechSynthesizer, 'call', autospec=True, side_effect=synthesize), \
             patch.object(dashscope, 'api_key', None):
            bailian.save('合成测试', str(target), api_key='test-sdk-key',
                         rate=1.2, volume=65, pitch=0.9)

        self.assertEqual(target.read_bytes(), b'RIFFtest-audio')
        self.assertEqual(observed['text'], '合成测试')
        self.assertEqual(observed['headers']['Authorization'], 'Bearer test-sdk-key')
        self.assertEqual(observed['url'], bailian._DEFAULT_WS_URL)
        payload = observed['request']['payload']
        self.assertEqual(payload['model'], 'cosyvoice-v3-flash')
        parameters = payload['parameters']
        for name, expected in {'voice': 'longanyang', 'volume': 65, 'rate': 1.2,
                               'pitch': 0.9, 'format': 'wav', 'sample_rate': 22050}.items():
            self.assertEqual(parameters[name], expected, name)

    def test_bailian_sdk_callback_error_reaches_the_caller(self):
        def fail(synthesizer, _text):
            synthesizer.callback.on_error('test-service-error')
            synthesizer.callback.on_close()

        with patch.object(SpeechSynthesizer, 'call', autospec=True, side_effect=fail), \
             patch.object(dashscope, 'api_key', None):
            with self.assertRaisesRegex(RuntimeError, 'test-service-error'):
                bailian.save('合成测试', str(self.root / 'failed.wav'), api_key='test-sdk-key')

    def test_qwen_clone_uses_sdk_request_conversion_and_response_parsing(self):
        audio_url = 'https://example.invalid/test-audio.wav'
        response = DashScopeAPIResponse(status_code=200, output={'audio': {'url': audio_url}})
        target = str(self.root / '复刻.wav')
        with patch('dashscope.client.base_api.BaseApi.call', return_value=response) as send, \
             patch.object(qwen_clone, '_download_audio') as download:
            qwen_clone.save('复刻测试', target, model=qwen_clone.VC_MODELS[0],
                            voice='test-voice', api_key='test-sdk-key',
                            workspace_id='test-workspace', language_type='Chinese')

        request = send.call_args.kwargs
        self.assertEqual(request['model'], qwen_clone.VC_MODELS[0])
        self.assertEqual(request['api_key'], 'test-sdk-key')
        self.assertEqual(request['input']['text'], '复刻测试')
        self.assertEqual(request['input']['voice'], 'test-voice')
        self.assertEqual(request['input']['language_type'], 'Chinese')
        self.assertEqual(request['base_address'],
                         'https://test-workspace.cn-beijing.maas.aliyuncs.com/api/v1')
        download.assert_called_once_with(audio_url, target, request_timeout=60)

    def test_reference_upload_uses_sdk_certificate_and_file_upload(self):
        source = self.root / 'reference.wav'
        source.write_bytes(b'RIFFtest-audio')
        certificate = {
            'oss_access_key_id': 'test-oss-key', 'signature': 'test-signature',
            'policy': 'test-policy', 'upload_dir': 'temporary/sdk',
            'x_oss_object_acl': 'private', 'x_oss_forbid_overwrite': 'true',
            'upload_host': 'https://example.invalid/upload',
        }
        response = DashScopeAPIResponse(status_code=200, output=certificate)

        def upload(url, *, files, data, **kwargs):
            self.assertEqual(url, certificate['upload_host'])
            self.assertEqual(files['file'].read(), b'RIFFtest-audio')
            self.assertEqual(data['key'], 'temporary/sdk/reference.wav')
            return Mock(status_code=200)

        base_url = 'https://test-workspace.cn-beijing.maas.aliyuncs.com/api/v1'
        with patch.object(OssUtils, 'get_upload_certificate', return_value=response) as policy, \
             patch('requests.Session.post', side_effect=upload):
            result = qwen_clone._upload_reference_audio(
                str(source), model='voice-enrollment', api_key='test-sdk-key', base_url=base_url)

        self.assertEqual(result, 'oss://temporary/sdk/reference.wav')
        policy.assert_called_once_with(model='voice-enrollment', api_key='test-sdk-key',
                                       base_address=base_url)

    def test_tts_engine_passes_model_voices_and_explicit_clone_kwargs(self):
        from tts_engine import TTSEngine

        engine = TTSEngine()
        engine.set_mode('bailian')
        alt_model = next(m for m in bailian.MODEL_VOICES if m != 'cosyvoice-v3-flash')
        alt_voices = bailian.MODEL_VOICES[alt_model]
        target_voice = alt_voices[-1]
        engine.set_current_option('model', 'cosyvoice-v3-flash')
        engine.set_current_option('api_key', 'demo-key')
        engine._voice_name_map[f'bailian:{alt_model}'] = target_voice
        with patch('tts_engine.bailian.save') as mock_save:
            engine.save_file('你好', 'out.wav', model=alt_model)
        _, kwargs = mock_save.call_args
        self.assertEqual((kwargs['model'], kwargs['voices'], kwargs['voice_index']),
                         (alt_model, alt_voices, alt_voices.index(target_voice)))

        engine.set_mode('qwen_clone')
        engine.set_current_option('voice', 'old_voice')
        engine.set_current_option('model', 'old-model')
        with patch('tts_engine.qwen_clone_engine.save') as mock_clone, \
             patch('tts_engine.qwen_clone_engine.list_voices') as mock_list:
            engine.save_file(
                '测试文本', 'clone.wav', voice='explicit_voice',
                model='qwen3-tts-vc-2026-01-22', api_key='demo-key',
                region='ap-southeast-1', workspace_id='ws-1',
            )
        mock_list.assert_not_called()
        _, ckwargs = mock_clone.call_args
        self.assertEqual(ckwargs['voice'], 'explicit_voice')
        self.assertEqual(ckwargs['model'], 'qwen3-tts-vc-2026-01-22')
        self.assertEqual(ckwargs['api_key'], 'demo-key')
        self.assertEqual(ckwargs['region'], 'ap-southeast-1')
        self.assertEqual(ckwargs['workspace_id'], 'ws-1')
        self.assertNotIn('optimize_instructions', ckwargs)

    def test_qwen_clone_caches_fallback_voices_and_propagates_http_errors(self):
        from contextlib import nullcontext

        from app.audio.concurrency import RequestGate, SynthesisHttpError, SynthesisSession
        from tts_engine import TTSEngine

        engine = TTSEngine()
        engine.set_mode('qwen_clone')
        engine.set_current_option('voice', None)
        engine.set_current_option('api_key', 'demo-key')
        engine.set_current_option('model', 'qwen3-tts-vc-2026-01-22')
        engine.set_current_option('workspace_id', 'ws-1')

        # 1) voice=None 不得变成字符串 'None'，且同一 SynthesisSession 内仅查询一次音色列表并复用 session.http()。
        fake_http = Mock()
        session = SynthesisSession(RequestGate(2, 0), lambda: False)
        engine._synthesis_session = session
        self.addCleanup(lambda: setattr(engine, '_synthesis_session', None))
        with patch.object(session, 'http', return_value=fake_http), \
             patch('tts_engine.qwen_clone_engine.list_voices',
                   return_value=[{'voice': 'cloned_v1'}]) as mock_list, \
             patch('tts_engine.qwen_clone_engine.save') as mock_save:
            engine.save_file_by_mode('qwen_clone', '第一句', str(self.root / 'a.wav'), voice=None)
            engine.save_file_by_mode('qwen_clone', '第二句', str(self.root / 'b.wav'), voice=None)
        mock_list.assert_called_once()
        self.assertIs(mock_list.call_args.kwargs.get('http_session'), fake_http)
        self.assertEqual([call.kwargs['voice'] for call in mock_save.call_args_list],
                         ['cloned_v1', 'cloned_v1'])
        engine._synthesis_session = None

        # 2) list_voices 返回 HTTP 401 时必须抛出 SynthesisHttpError 并在首次失败后直接中止（不重试、不伪装成无音色）。
        resp_401 = Mock(status_code=401, headers={})
        resp_401.json.return_value = {'code': 'InvalidApiKey', 'message': 'Invalid API-key provided.'}
        gate = Mock()
        gate.slot.side_effect = lambda _cancel: nullcontext()
        with patch.object(engine, '_request_gate', return_value=gate), \
             patch('requests.post', return_value=resp_401) as post_401, \
             patch('tts_engine.interruptible_wait') as pause_401:
            with self.assertRaisesRegex(RuntimeError, 'API Key 无效') as raised:
                engine._synthesize_file_by_mode('qwen_clone', '测试', str(self.root / 'c.wav'),
                                                retry_times=2, voice=None)
        self.assertIsInstance(raised.exception.__cause__, SynthesisHttpError)
        self.assertEqual(raised.exception.__cause__.status_code, 401)
        self.assertEqual(post_401.call_count, 1)
        pause_401.assert_not_called()

        # 3) list_voices 返回 HTTP 429 时进入退避重试并在下次成功时完成合成。
        resp_429 = Mock(status_code=429, headers={'Retry-After': '1'})
        resp_429.json.return_value = {'code': 'Throttling', 'message': 'Rate limit exceeded'}
        resp_200 = Mock(status_code=200, headers={})
        resp_200.json.return_value = {'output': {'voice_list': [{'voice': 'recovered_v2'}]}}
        with patch.object(engine, '_request_gate', return_value=gate), \
             patch('requests.post', side_effect=[resp_429, resp_200]) as post_retry, \
             patch('tts_engine.qwen_clone_engine.save') as mock_save_retry, \
             patch('tts_engine.interruptible_wait') as pause_retry:
            engine._synthesize_file_by_mode('qwen_clone', '测试', str(self.root / 'd.wav'),
                                            retry_times=2, voice=None)
        self.assertEqual(post_retry.call_count, 2)
        pause_retry.assert_called_once()
        self.assertEqual(mock_save_retry.call_args.kwargs['voice'], 'recovered_v2')

