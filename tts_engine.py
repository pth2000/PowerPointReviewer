"""统一调度 TTS 引擎，并维护按引擎隔离的配置、音色选择和缓存身份。"""

import copy
import hashlib
import json
import random
import tempfile
import wave
from contextlib import contextmanager
from io import BytesIO
from pathlib import Path

from app import paths
from app.audio import processing as audio_processing
from app.audio import segments as segment_audio
from app.audio import sentence_cache
from app.audio.captions import CONTINUOUS_MODE, SENTENCE_MODE, split_sentences, write_captions
from app.audio.concurrency import (
    SynthesisSession,
    check_cancelled,
    error_status,
    interruptible_wait,
    request_gate,
    retry_after,
)
from app.audio.sentences import SentenceGenerationError
from engines import bailian, defs
from engines import edge_tts as edge_tts_engine
from engines import pyttsx3 as pyttsx3_engine
from engines import qwen_clone as qwen_clone_engine
from engines import qwentts as qwentts_engine


class TTSEngine:
    """基于引擎注册表提供统一的配置、音色和合成接口。"""

    # 初始化

    def __init__(self) -> None:
        self._engine_defs = defs.ENGINE_DEFS
        # 在线引擎不需要 SAPI，延迟到首次访问本地音色时再枚举。
        self._local_voices = None
        self._local_voice_names = None

        self._current_engine_index = 0
        # 每个引擎持有独立设置，切换后可以恢复该引擎上次使用的参数。
        self._engine_settings: dict[str, dict] = {}
        self._voice_index_map: dict[str, int] = {}
        # 音色列表会随地区或模型整体变化。名称按作用域保存，避免裸索引指向另一种音色，
        # 也避免同一引擎下不同地区的选择互相覆盖。
        self._voice_name_map: dict[str, str] = {}
        self._qwentts_service_info = None
        self._synthesis_session = None
        for engine_def in self._engine_defs:
            eid = engine_def['id']
            self._engine_settings[eid] = {
                item['key']: item['default'] for item in engine_def.get('options', [])
            }
            self._voice_index_map[eid] = 0

    # 引擎选择

    def snapshot(self):
        """隔离一次生成使用的配置，界面修改不影响正在生成的音频。"""
        engine = copy.copy(self)
        for key in ('_engine_settings', '_voice_index_map', '_voice_name_map', '_qwentts_service_info'):
            setattr(engine, key, copy.deepcopy(getattr(self, key)))
        return engine

    def get_engine_names(self) -> list[str]:
        """返回注册表顺序下的引擎显示名称。"""
        return [item['name'] for item in self._engine_defs]

    def get_mode(self):
        """返回当前引擎的稳定 ID。"""
        return self._engine_defs[self._current_engine_index]['id']

    def get_mode_index(self):
        """返回当前引擎在注册表中的索引。"""
        return self._current_engine_index

    def set_mode(self, mode):
        """按有效索引或引擎 ID 切换当前引擎；非法值保持原状态。"""
        if isinstance(mode, int):
            if 0 <= mode < len(self._engine_defs):
                self._current_engine_index = mode
            return

        if isinstance(mode, str):
            for i, item in enumerate(self._engine_defs):
                if item['id'] == mode:
                    self._current_engine_index = i
                    return

    def get_current_engine_definition(self):
        """返回当前引擎的完整注册定义。"""
        return self._engine_defs[self._current_engine_index]

    # 生成策略

    def can_parallel_generate(self):
        """返回当前引擎是否允许并行合成。"""
        return bool(self.get_current_engine_definition().get('parallel_enabled', False))

    def get_parallel_workers(self):
        """返回当前引擎建议的并行任务数。"""
        return int(self.get_current_engine_definition().get('parallel_workers', 1))

    @contextmanager
    def synthesis_session(self, cancelled):
        session = SynthesisSession(self._request_gate(self.get_mode()), cancelled)
        previous, self._synthesis_session = self._synthesis_session, session
        try:
            yield
        finally:
            self._synthesis_session = previous
            session.close()

    def _request_gate(self, mode):
        values = self._engine_settings.get(mode, {})
        identity = (mode, values.get('api_key', ''), values.get('region', ''),
                    values.get('ws_url', values.get('base_url', '')), values.get('model', ''))
        definition = next(item for item in self._engine_defs if item['id'] == mode)
        workers = definition['parallel_workers'] if definition['parallel_enabled'] else 1
        interval = 0.4 if mode in ('bailian', 'qwen_clone') else 0.0
        return request_gate(identity, workers, interval)

    # 引擎选项

    def get_current_options_schema(self):
        """返回当前引擎的可配置项 schema。"""
        return self.get_current_engine_definition().get('options', [])

    def get_option_choices(self, option_schema) -> list[str]:
        """解析 choice 选项的运行期可选值。

        定义了 ``choices_provider`` 时优先调用动态来源；失败或返回空列表时使用 schema
        中的静态选项。
        """
        provider = option_schema.get('choices_provider')
        if provider == 'edge_locales':
            try:
                choices = edge_tts_engine.list_locales()
                if choices:
                    return choices
            except Exception as e:
                print(f'[TTS] 动态选项 {provider} 获取失败，使用静态列表：{e}')

        if provider == 'qwen_languages':
            model = self._engine_settings.get('qwen_clone', {}).get('model', '')
            return list(qwen_clone_engine.AUDIO_LANGUAGE_TYPES if qwen_clone_engine.is_audio_tts(model)
                        else qwen_clone_engine.VC_LANGUAGE_TYPES)

        return [str(item) for item in option_schema.get('choices', [])]

    def option_default(self, engine_id: str, key: str, fallback=''):
        """返回注册表中某个配置项的默认值。

        引擎设置在构造时已按注册表填充，此处供取值时兜底，
        避免在调用点重复写死模型名之类的字面量。
        """
        for engine_def in self._engine_defs:
            if engine_def['id'] != engine_id:
                continue
            for item in engine_def.get('options', []):
                if item.get('key') == key:
                    return item.get('default', fallback)
        return fallback

    def get_current_option_values(self):
        """返回当前引擎设置的浅拷贝。"""
        mode = self.get_mode()
        return self._engine_settings.get(mode, {}).copy()

    def set_current_option(self, key, value):
        """写入当前引擎的一项设置。"""
        mode = self.get_mode()
        if mode not in self._engine_settings:
            return
        settings = self._engine_settings[mode]
        if mode == 'qwentts' and key == 'base_url' and settings.get(key) != value:
            self._voice_name_map[self.get_voice_scope()] = str(settings.get('voice', '')).strip()
            settings[key] = value
            settings['model'] = ''
            settings['voice'] = ''
            self._qwentts_service_info = None
            return
        if mode == 'qwen_clone' and key in ('model', 'region', 'workspace_id') and settings.get(key) != value:
            # 更换模型或账户作用域前保存选择，新作用域没有选择时清空旧音色。
            old_scope = self.get_voice_scope()
            self._voice_name_map[old_scope] = str(settings.get('voice', '')).strip()
            settings[key] = value
            settings['voice'] = self._voice_name_map.get(self.get_voice_scope(), '')
            return
        self._engine_settings[mode][key] = value

    # 持久化

    def export_persistent_state(self):
        """导出可直接写入 JSON 的引擎状态快照。"""
        return {
            'engine_mode': self.get_mode(),
            'engine_settings': {k: dict(v) for k, v in self._engine_settings.items()},
            'voice_index_map': dict(self._voice_index_map),
            'voice_name_map': dict(self._voice_name_map),
        }

    def import_persistent_state(self, state):
        """按注册表白名单恢复引擎状态，并忽略未知或损坏字段。"""
        if not isinstance(state, dict):
            return False

        self._qwentts_service_info = None

        engine_settings = state.get('engine_settings', {})
        if isinstance(engine_settings, dict):
            engine_option_map = {
                item['id']: {opt.get('key') for opt in item.get('options', [])}
                for item in self._engine_defs
            }
            for engine_id, settings in engine_settings.items():
                if engine_id not in self._engine_settings or not isinstance(settings, dict):
                    continue
                valid_keys = engine_option_map.get(engine_id, set())
                for key, value in settings.items():
                    if key in valid_keys:
                        self._engine_settings[engine_id][key] = value

        voice_index_map = state.get('voice_index_map', {})
        if isinstance(voice_index_map, dict):
            for engine_id, index in voice_index_map.items():
                if engine_id in self._voice_index_map:
                    try:
                        self._voice_index_map[engine_id] = int(index)
                    except Exception:
                        pass

        voice_name_map = state.get('voice_name_map', {})
        if isinstance(voice_name_map, dict):
            # 作用域键由地区或模型动态组成，无法静态枚举，因此这里只规范化键值类型。
            for scope, name in voice_name_map.items():
                self._voice_name_map[str(scope)] = str(name)

        engine_mode = state.get('engine_mode')
        if engine_mode is not None:
            self.set_mode(engine_mode)

        return True

    # 音色选择

    def _ensure_local_voices(self):
        """按需枚举本机语音，结果只求一次。"""
        if self._local_voices is None:
            self._local_voices, self._local_voice_names = pyttsx3_engine.init_voices()
        return self._local_voices, self._local_voice_names

    def get_voices_list(self):
        """返回当前引擎和作用域下的可用音色名称。"""
        mode = self.get_mode()
        if mode == 'qwentts':
            info = self.get_qwentts_service_info()
            return list(info['voices']) if info else []
        if mode == 'local':
            return self._ensure_local_voices()[1]
        if mode == 'edge':
            settings = self._engine_settings.get('edge', {})
            return edge_tts_engine.voices_for_locale(
                settings.get('locale', edge_tts_engine.DEFAULT_LOCALE))
        if mode == 'bailian':
            model = self._engine_settings['bailian'].get('model', 'cosyvoice-v3-flash')
            return bailian.MODEL_VOICES.get(model, bailian.VOICES)
        if mode == 'qwen_clone':
            settings = self._engine_settings.get('qwen_clone', {})
            try:
                voice_items = qwen_clone_engine.list_voices(
                    api_key=settings.get('api_key', ''),
                    region=settings.get('region', 'cn-beijing'),
                    page_size=100,
                    page_index=0,
                    target_model=settings.get('model', ''),
                    workspace_id=settings.get('workspace_id', ''),
                )
                voices = [item.get('voice', '') for item in voice_items if item.get('voice', '')]
                if voices:
                    return voices
            except Exception as e:
                print(f'[TTS][qwen_clone] 获取音色列表失败：{e}')

            fallback_voice = str(settings.get('voice', '')).strip()
            return [fallback_voice] if fallback_voice else []
        return []

    def get_qwentts_service_info(self):
        """设置页只读取已查询的目录，不在 GUI 线程访问服务。"""
        return self._qwentts_service_info

    def apply_qwentts_service_info(self, info: dict) -> bool:
        """应用连接结果并恢复该服务、模型下的音色；忽略地址已变的旧结果。"""
        settings = self._engine_settings['qwentts']
        if qwentts_engine.normalize_base_url(settings['base_url']) != info['base_url']:
            return False
        old_scope = self._qwentts_voice_scope(settings)
        self._voice_name_map[old_scope] = str(settings.get('voice', '')).strip()
        settings['model'] = info['model']
        scope = self._qwentts_voice_scope(settings)
        voice = self._voice_name_map.get(scope, '')
        if voice not in info['voices']:
            voice = info['voices'][0] if info['voices'] else ''
        settings['voice'] = voice
        self._voice_name_map[scope] = voice
        self._voice_index_map['qwentts'] = info['voices'].index(voice) if voice else 0
        self._qwentts_service_info = dict(info, voices=list(info['voices']))
        return True

    @staticmethod
    def _qwentts_voice_scope(settings):
        address = str(settings.get('base_url', '')).strip().rstrip('/')
        try:
            address = qwentts_engine.normalize_base_url(address)
        except (RuntimeError, ValueError):
            pass  # 用户输入中的不完整地址不应打断界面编辑。
        return f"qwentts:{address}:{settings.get('model', '')}"

    def get_voice_scope(self) -> str:
        """返回当前音色选择的持久化作用域。

        Edge 按语言地区隔离，百炼按模型隔离，其余引擎直接使用引擎 ID。
        """
        mode = self.get_mode()
        settings = self._engine_settings.get(mode, {})
        if mode == 'edge':
            return f"edge:{settings.get('locale', edge_tts_engine.DEFAULT_LOCALE)}"
        if mode == 'bailian':
            return f"bailian:{settings.get('model', '')}"
        if mode == 'qwentts':
            return self._qwentts_voice_scope(settings)
        if mode == 'qwen_clone':
            # 复刻音色按地域、工作空间与模型分开记录。
            return (f"qwen_clone:{settings.get('region', 'cn-beijing')}:"
                    f"{settings.get('workspace_id', '')}:{settings.get('model', '')}")
        return mode

    def set_voice(self, index, name: str | None = None):
        """保存当前音色索引，并按作用域保存可选的稳定名称。"""
        mode = self.get_mode()
        self._voice_index_map[mode] = int(index)
        if name is not None:
            self._voice_name_map[self.get_voice_scope()] = str(name).strip()
            if mode == 'qwentts':
                self._engine_settings[mode]['voice'] = str(name).strip()

    def resolve_voice_index(self, voices: list[str]) -> int:
        """在新音色列表中按名称恢复选择，再回退到仍有效的历史索引。"""
        if not voices:
            return 0

        name = self._voice_name_map.get(self.get_voice_scope(), '').strip()
        if name and name in voices:
            return voices.index(name)

        index = self._voice_index_map.get(self.get_mode(), 0)
        return index if 0 <= index < len(voices) else 0

    def get_selected_voice_name(self) -> str:
        """返回当前音色名称，供缓存身份和会话记录使用。"""
        mode = self.get_mode()
        settings = self._engine_settings.get(mode, {})

        # 千问音色列表需要联网，而该方法会在 GUI 线程保存会话时调用；直接读取配置可避免卡顿。
        if mode in ('qwen_clone', 'qwentts'):
            return str(settings.get('voice', '')).strip()

        voices = self.get_voices_list()
        if not voices:
            return ''

        return str(voices[self.resolve_voice_index(voices)])

    def validate_generation_settings(self):
        """后台生成前核验服务模型，避免换模型后复用旧缓存。"""
        mode = self.get_mode()
        if mode == 'qwentts':
            settings = self._engine_settings[mode]
            qwentts_engine.check_model(settings.get('base_url', ''), settings.get('model', ''))

    def get_generation_profile(self):
        """返回参与缓存键计算的完整生成配置快照。

        同一索引会因地区、模型或系统音色变化而指向不同对象，因此快照必须包含音色名称。
        """
        mode = self.get_mode()
        profile = {
            'mode': mode,
            'options': self._engine_settings.get(mode, {}).copy(),
            'voice_index': int(self._voice_index_map.get(mode, 0)),
            'voice_name': self._voice_name_map.get(self.get_voice_scope(), ''),
        }
        if profile['options'].get('sentence_mode') != SENTENCE_MODE:
            profile['options'].pop('sentence_mode', None)
        else:
            profile['sentence_segmentation'] = 2
        if mode == 'qwentts':
            profile['audio_processing'] = audio_processing.PROCESSING_VERSION
        elif any(profile['options'].get(key, 0) for key in ('leading_silence_ms', 'trailing_silence_ms')):
            profile['audio_processing'] = 'minimum-silence-v1'
        else:
            # 默认关闭时沿用其他模式原来的缓存身份。
            profile['options'].pop('leading_silence_ms', None)
            profile['options'].pop('trailing_silence_ms', None)
        return segment_audio.public_profile(profile)

    def get_output_extension(self, mode: str | None = None) -> str:
        """返回指定或当前引擎的默认输出扩展名，不含点号。"""
        target_mode = mode or self.get_mode()
        if target_mode == 'edge':
            settings = self._engine_settings.get(target_mode, {})
            return 'wav' if (settings.get('sentence_mode') == SENTENCE_MODE or any(
                settings.get(key, 0) for key in ('leading_silence_ms', 'trailing_silence_ms'))) else 'mp3'
        return 'wav'

    def create_qwen_clone_voice(self, reference_audio_path: str, *, preferred_name: str | None = None) -> str:
        """创建千问复刻音色，返回 ID 供用户明确选择使用。"""
        settings = self._engine_settings.get('qwen_clone', {})
        model = str(settings.get('model') or self.option_default('qwen_clone', 'model'))
        region = str(settings.get('region', 'cn-beijing'))
        api_key = str(settings.get('api_key', ''))
        audio_mime_type = str(settings.get('audio_mime_type', 'audio/mpeg'))
        name = preferred_name if preferred_name is not None else str(settings.get('preferred_name', 'ppt_reviewer'))

        voice = qwen_clone_engine.create_voice(
            reference_audio_path=reference_audio_path,
            target_model=model,
            preferred_name=name,
            audio_mime_type=audio_mime_type,
            api_key=api_key,
            region=region,
            workspace_id=str(settings.get('workspace_id', '')),
        )
        return voice

    def delete_qwen_clone_voice(self, voice: str) -> None:
        """使用当前千问账户和地域删除指定复刻音色。"""
        settings = self._engine_settings.get('qwen_clone', {})
        qwen_clone_engine.delete_voice(
            voice=voice,
            api_key=str(settings.get('api_key', '')),
            region=str(settings.get('region', 'cn-beijing')),
            target_model=str(settings.get('model', '')),
            workspace_id=str(settings.get('workspace_id', '')),
        )

    def list_qwen_clone_voice_items(self) -> list[dict]:
        """返回当前千问账户下的复刻音色详情。"""
        settings = self._engine_settings.get('qwen_clone', {})
        return qwen_clone_engine.list_voices(
            api_key=str(settings.get('api_key', '')),
            region=str(settings.get('region', 'cn-beijing')),
            page_size=100,
            page_index=0,
            target_model=str(settings.get('model', '')),
            workspace_id=str(settings.get('workspace_id', '')),
        )

    @staticmethod
    def normalize_text_for_cache(text: str) -> str:
        """折叠空白差异，减少语义相同文本的重复缓存。"""
        return ' '.join(text.strip().split())

    def build_audio_cache_key(self, text: str, generation_profile: dict | None = None) -> str:
        """根据规范化文本和生成配置计算稳定的 SHA-256 缓存键。"""
        profile = segment_audio.public_profile(generation_profile or self.get_generation_profile())
        if profile.get('options', {}).get('sentence_mode') == SENTENCE_MODE:
            normalized = '\n'.join(self.normalize_text_for_cache(line)
                                   for line in text.splitlines() if line.strip())
        else:
            normalized = self.normalize_text_for_cache(text)
        payload = {
            'version': 1,
            'text': normalized,
            'profile': profile,
        }
        raw = json.dumps(payload, ensure_ascii=False, sort_keys=True)
        return hashlib.sha256(raw.encode('utf-8')).hexdigest()

    # 音频合成

    def _sentence_profile(self, mode, rate, volume, voice_index, overrides):
        """按合成配置隔离句子缓存，段落头尾留白单独处理。"""
        engine = self.snapshot()
        engine.set_mode(mode)
        values = engine._engine_settings[mode]
        for key in values:
            if key in overrides:
                values[key] = overrides[key]
        if rate is not None:
            values['rate'] = rate
        if volume is not None:
            values['volume'] = volume
        if voice_index is not None:
            engine._voice_index_map[mode] = voice_index
        profile = engine.get_generation_profile()
        for key in ('leading_silence_ms', 'trailing_silence_ms', 'sentence_mode'):
            profile['options'].pop(key, None)
        profile.pop('sentence_segmentation', None)
        if mode != 'qwentts':
            profile.pop('audio_processing', None)
        return profile

    def _effective_cancelled(self, kwargs):
        cancelled = kwargs.get('cancelled')
        if cancelled is not None:
            return cancelled
        if self._synthesis_session is not None:
            return self._synthesis_session.cancelled
        return lambda: False

    def _resolve_qwen_clone_voices(self, *, model, api_key, region, workspace_id, voice_cache=None):
        cache_key = (model, api_key, region, workspace_id)
        session = self._synthesis_session

        def fetch():
            voice_items = qwen_clone_engine.list_voices(
                api_key=api_key,
                region=region,
                page_size=100,
                page_index=0,
                target_model=model,
                workspace_id=workspace_id,
                **({'http_session': session.http()} if session else {}),
            )
            return [item.get('voice', '') for item in voice_items if item.get('voice', '')]

        if session is not None:
            return session.cached_value(cache_key, fetch)
        if voice_cache is not None:
            if cache_key not in voice_cache:
                voice_cache[cache_key] = fetch()
            return voice_cache[cache_key]
        return fetch()

    def prepare_sentence(self, text, *, mode=None, rate=None, volume=None, voice_index=None, **kwargs):
        """生成或读取一句配音，返回缓存键、PCM 内容和命中标记。"""
        from app.audio.decode import decode_wav

        mode = mode or self.get_mode()
        cancelled = self._effective_cancelled(kwargs)
        directory = Path(kwargs.get('sentence_cache_dir', paths.AUDIO_CACHE_DIR))
        profile = self._sentence_profile(mode, rate, volume, voice_index, kwargs)
        key = sentence_cache.cache_key(text, profile)

        def generate(target):
            source = target.with_name('source.mp3' if mode == 'edge' else 'source.wav')
            self._synthesize_file_by_mode(mode, text, str(source), rate, volume, voice_index,
                                         **{**kwargs, 'leading_silence_ms': 0, 'trailing_silence_ms': 0})
            decode_wav(source, target, cancelled, normalize=True)

        state = []
        content = sentence_cache.get_or_generate(
            directory, key, generate, force=bool(kwargs.get('force_sentence_regeneration', False)),
            cancelled=cancelled, report=state.append)
        return key, content, state[0]

    def _save_sentence_audio(self, mode, text, path, rate, volume, voice_index, **kwargs):
        """复用或生成各句音频，合并成讲稿段并记录实际采样帧边界。"""
        if Path(path).suffix.lower() != '.wav':
            raise RuntimeError('短句配音需要保存为 WAV，请重新生成配音。')
        settings = self._engine_settings.get(mode, {})
        leading = kwargs.get('leading_silence_ms', settings.get('leading_silence_ms', 0))
        trailing = kwargs.get('trailing_silence_ms', settings.get('trailing_silence_ms', 0))
        audio_processing.validate_options(1.0, leading, trailing)
        output = BytesIO()
        cues, cursor = [], 0
        cancelled = self._effective_cancelled(kwargs)
        sentence_kwargs = kwargs if self._synthesis_session is not None or '_voice_cache' in kwargs else {
            **kwargs, '_voice_cache': {},
        }
        with wave.open(output, 'wb') as writer:
            writer.setnchannels(1)
            writer.setsampwidth(2)
            writer.setframerate(48000)
            sentences = split_sentences(text)
            for number, sentence in enumerate(sentences, 1):
                if cancelled():
                    raise InterruptedError('配音生成已停止')
                try:
                    key, cached, reused = self.prepare_sentence(
                        sentence, mode=mode, rate=rate, volume=volume, voice_index=voice_index, **sentence_kwargs)
                except InterruptedError:
                    raise
                except Exception as exc:
                    raise SentenceGenerationError(number, str(exc)) from exc
                with wave.open(BytesIO(cached), 'rb') as reader:
                    frames = reader.getnframes()
                    if frames <= 0:
                        raise RuntimeError('短句配音为空，请重新生成。')
                    writer.writeframes(reader.readframes(frames))
                cues.append({'start': cursor, 'end': cursor + frames, 'text': sentence, 'source_key': key})
                cursor += frames
                progress = kwargs.get('sentence_progress')
                if progress is not None:
                    progress(number, len(sentences), reused)
        content = write_captions(output.getvalue(), cues)
        content = audio_processing.process_wav(
            content, leading_silence_ms=leading, trailing_silence_ms=trailing)
        if cancelled():
            raise InterruptedError('配音生成已停止')
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)

    def save_file_by_mode(self, mode: str, text: str, path: str,
                          rate=None, volume=None, voice_index=None, **kwargs) -> None:
        """按模式合成，再统一补足可选的最低头尾留白。"""
        settings = self._engine_settings.get(mode, {})
        sentence_mode = kwargs.get('sentence_mode', settings.get('sentence_mode', CONTINUOUS_MODE))
        if sentence_mode == SENTENCE_MODE and text.strip():
            self._save_sentence_audio(mode, text, path, rate, volume, voice_index, **kwargs)
            return
        leading = kwargs.get('leading_silence_ms', settings.get('leading_silence_ms', 0))
        trailing = kwargs.get('trailing_silence_ms', settings.get('trailing_silence_ms', 0))
        audio_processing.validate_options(1.0, leading, trailing)
        if not leading and not trailing:
            self._synthesize_file_by_mode(mode, text, path, rate, volume, voice_index, **kwargs)
            return

        cancelled = self._effective_cancelled(kwargs)
        target = Path(path)
        if mode == 'edge':
            from app.audio.decode import decode_edge_wav
            if target.suffix.lower() != '.wav':
                raise RuntimeError('无法生成带留白的配音，请关闭留白设置后重试。')
            with tempfile.TemporaryDirectory(prefix='ppt-edge-audio-') as folder:
                source = Path(folder) / 'source.mp3'
                self._synthesize_file_by_mode(mode, text, str(source), rate, volume, voice_index, **kwargs)
                check_cancelled(cancelled)
                content = decode_edge_wav(source, cancelled=cancelled)
        else:
            self._synthesize_file_by_mode(mode, text, path, rate, volume, voice_index, **kwargs)
            check_cancelled(cancelled)
            content = target.read_bytes()
        check_cancelled(cancelled)
        content = audio_processing.process_wav(content, leading_silence_ms=leading, trailing_silence_ms=trailing)
        check_cancelled(cancelled)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)

    def _synthesize_file_by_mode(self, mode: str, text: str, path: str,
                                 rate=None, volume=None, voice_index=None, **kwargs) -> None:
        """按指定引擎合成音频，并执行该引擎注册的重试策略。

        显式参数优先于已保存设置；值为 ``None`` 时回退到对应引擎的当前设置。
        """
        if mode not in ('local', 'edge', 'bailian', 'qwen_clone', 'qwentts'):
            raise RuntimeError(f'不支持的引擎模式：{mode}')

        # 调用方可以临时覆盖注册表中的重试策略，用于特定批处理任务。
        engine_def = next((e for e in self._engine_defs if e['id'] == mode), {})
        retry_times = int(kwargs.get('retry_times', engine_def.get('retry_times', 0)))
        retry_delay = float(kwargs.get('retry_delay', engine_def.get('retry_delay', 0.0)))

        # 显式调用参数具有最高优先级，未传入的参数再从引擎设置中补齐。
        settings = self._engine_settings.get(mode, {})
        r_rate = rate if rate is not None else settings.get('rate')
        r_volume = volume if volume is not None else settings.get('volume')
        r_voice = voice_index if voice_index is not None else self._voice_index_map.get(mode, 0)

        session = self._synthesis_session
        cancelled = self._effective_cancelled(kwargs)
        gate = session.gate if session else self._request_gate(mode)
        last_error = None
        for attempt in range(retry_times + 1):
            check_cancelled(cancelled)
            try:
                with gate.slot(cancelled):
                    self._synthesize_once(mode, text, path, r_rate, r_volume, r_voice, settings, kwargs, voice_index)
                check_cancelled(cancelled)
                gate.succeeded()
                return
            except InterruptedError:
                raise
            except Exception as exc:
                last_error = exc
                status = error_status(exc)
                if status is not None and status != 429 and not 500 <= status < 600:
                    break
                if attempt == retry_times:
                    break
                delay = max(retry_after(exc), retry_delay * 2 ** attempt + random.uniform(0, 0.2))
                if status == 429:
                    gate.throttle(delay)
                interruptible_wait(delay, cancelled)
        raise RuntimeError(f'语音生成失败：{last_error}') from last_error

    def _synthesize_once(self, mode, text, path, r_rate, r_volume, r_voice, settings, kwargs, voice_index):
        if mode == 'local':
            pyttsx3_engine.save(
                text, path,
                voices=self._ensure_local_voices()[0],
                rate=r_rate, volume=r_volume, voice_index=r_voice,
            )
        elif mode == 'edge':
            locale = str(kwargs.get('locale', settings.get(
                'locale', edge_tts_engine.DEFAULT_LOCALE)))
            voices = edge_tts_engine.voices_for_locale(locale)
            if voice_index is not None:
                idx = int(r_voice)
            else:
                saved_name = self._voice_name_map.get(f'edge:{locale}', '').strip()
                if saved_name and saved_name in voices:
                    idx = voices.index(saved_name)
                else:
                    idx = int(r_voice) if 0 <= int(r_voice) < len(voices) else 0
            edge_tts_engine.save(
                text, path,
                voice=voices[idx] if 0 <= idx < len(voices) else '',
                locale=locale,
                rate=r_rate, volume=r_volume,
                pitch=kwargs.get('pitch', settings.get('pitch', 0)),
            )
        elif mode == 'bailian':
            model = str(kwargs.get('model', settings.get('model', 'cosyvoice-v3-flash')))
            voices = bailian.MODEL_VOICES.get(model, bailian.VOICES)
            if voice_index is not None:
                idx = int(r_voice)
            else:
                saved_name = self._voice_name_map.get(f'bailian:{model}', '').strip()
                if saved_name and saved_name in voices:
                    idx = voices.index(saved_name)
                else:
                    idx = int(r_voice) if 0 <= int(r_voice) < len(voices) else 0
            bailian.save(
                text, path,
                voices=voices,
                voice_index=idx,
                rate=r_rate, volume=r_volume,
                pitch=kwargs.get('pitch', settings.get('pitch', 1.0)),
                model=model,
                api_key=kwargs.get('api_key', settings.get('api_key', '')),
                ws_url=kwargs.get('ws_url', settings.get(
                    'ws_url', 'wss://dashscope.aliyuncs.com/api-ws/v1/inference')),
            )
        elif mode == 'qwentts':
            qwentts_engine.save(
                text, path,
                base_url=str(kwargs.get('base_url', settings.get('base_url', qwentts_engine.DEFAULT_BASE_URL))),
                model=str(kwargs.get('model', settings.get('model', ''))),
                voice=str(kwargs.get('voice', settings.get('voice', ''))),
                instructions=str(kwargs.get('instructions', settings.get('instructions', ''))),
                request_timeout=int(kwargs.get('request_timeout', settings.get('request_timeout', 300))),
                seed=int(kwargs.get('seed', settings.get('seed', qwentts_engine.DEFAULT_SEED))),
                temperature=float(kwargs.get('temperature', settings.get(
                    'temperature', qwentts_engine.DEFAULT_TEMPERATURE))),
                speed=float(kwargs.get('speed', settings.get('speed', 1.0))),
                leading_silence_ms=0,
                trailing_silence_ms=0,
            )
        elif mode == 'qwen_clone':
            model = str(
                kwargs.get('model')
                or settings.get('model')
                or self.option_default('qwen_clone', 'model')
            )
            raw_api_key = kwargs['api_key'] if kwargs.get('api_key') is not None else settings.get('api_key', '')
            raw_region = kwargs['region'] if kwargs.get('region') is not None else settings.get('region', 'cn-beijing')
            raw_workspace = (
                kwargs['workspace_id']
                if kwargs.get('workspace_id') is not None
                else settings.get('workspace_id', '')
            )
            raw_voice = kwargs['voice'] if kwargs.get('voice') is not None else settings.get('voice', '')
            raw_language = (
                kwargs['language_type']
                if kwargs.get('language_type') is not None
                else settings.get('language_type', 'Chinese')
            )
            raw_instructions = (
                kwargs['instructions']
                if kwargs.get('instructions') is not None
                else settings.get('instructions', '')
            )
            api_key = str(raw_api_key or '')
            region = str(raw_region or 'cn-beijing')
            workspace_id = str(raw_workspace or '')
            selected_voice = str(raw_voice or '').strip()
            if not selected_voice:
                voices = self._resolve_qwen_clone_voices(
                    model=model,
                    api_key=api_key,
                    region=region,
                    workspace_id=workspace_id,
                    voice_cache=kwargs.get('_voice_cache'),
                )
                if voices:
                    idx = max(0, min(int(r_voice), len(voices) - 1))
                    selected_voice = voices[idx]

            qwen_clone_engine.save(
                text,
                path,
                model=model,
                voice=selected_voice,
                language_type=str(raw_language or 'Chinese'),
                instructions=str(raw_instructions or ''),
                api_key=api_key,
                region=region,
                workspace_id=workspace_id,
                rate=kwargs.get('rate', r_rate if r_rate is not None else 1.0),
                volume=kwargs.get('volume', r_volume if r_volume is not None else 50),
                pitch=kwargs.get('pitch', settings.get('pitch', 1.0)),
                request_timeout=int(kwargs.get('request_timeout', settings.get('request_timeout', 60))),
                **({'http_session': self._synthesis_session.http()} if self._synthesis_session else {}),
            )

    def save_file(self, text: str, path: str,
                  rate=None, volume=None, voice_index=None, **kwargs) -> None:
        """使用当前引擎合成音频，并允许临时覆盖设置。"""
        self.save_file_by_mode(
            self.get_mode(), text, path,
            rate=rate, volume=volume, voice_index=voice_index, **kwargs,
        )

if __name__ == '__main__':
    tts = TTSEngine()
