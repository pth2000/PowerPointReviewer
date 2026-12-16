"""管理应用偏好，并作为 settings.json 的唯一读写入口。

``TTSEngine`` 管理引擎参数，``AppSettings`` 管理其余偏好；``ConfigStore`` 将二者合并
到同一文件，避免多个写入方相互覆盖。
"""

import copy
import json
import tempfile
from pathlib import Path

from PySide6.QtCore import QObject, QTimer

from app import hotkeys
from app.ai_studio import lexicon as ai_studio_lexicon
from app.ai_studio import profiles as ai_studio_profiles
from app.ai_studio import prompts as ai_studio_prompts
from app.audio.countdown import MAX_COUNTDOWN_SECONDS, MIN_COUNTDOWN_SECONDS
from app.logging_setup import get_logger
from ui import theme


class AppSettings:
    """保存引擎无关的应用偏好，并对持久化数据逐字段容错。"""

    DEFAULTS = {
        # 外观
        'theme_mode': 'auto',
        'theme_color': theme.DEFAULT_COLOR,
        'ui_font': '',
        # 讲稿与播放
        'mark': '●',
        'script_comments_enabled': False,
        'animation_check_enabled': True,
        'auto_generate_audio': True,
        'countdown_enabled': True,
        'countdown_seconds': 5,
        'scroll_enabled': False,
        'slideshow_auto_start': True,
        'presentation_preference': 'auto',
        'slideshow_windowed': False,
        'slideshow_follow_page': True,
        'slideshow_sync_navigation': True,
        'slideshow_stop_on_exit': True,
        'compact_mode_auto_enter': False,
        'compact_mode_screen': 'slideshow',
        'compact_mode_orientation': 'horizontal',
        'compact_mode_font_size': 'medium',
        'compact_mode_show_script': False,
        'compact_mode_hide_capture': False,
        'compact_mode_position': {},
        'compact_mode_size': {},
        'resume_last_session': True,
        'last_session': {},
        'auto_check_updates': True,
        # 使用指引
        'onboarding_seen': False,
        'onboarding_tools_seen': False,
        # 全局热键
        'hotkeys_enabled': False,
        # 翻页方式：foreground 前台按键，com 演示软件接口，window 指定窗口
        'page_turn_mode': 'com',
        'page_turn_window': {},
        'hotkeys': dict(hotkeys.DEFAULT_BINDINGS),
        # 试听
        'preview_text': '这是一个试听音频，用于测试当前的语音设置',
        # 导出
        'export_dir': '',
        'video_recording': {},
        'video_recording_by_mode': {},
        'video_export_mode': 'native',
        # AI 讲稿审校工作台
        'ai_studio_scenario': 'pronunciation',
        'ai_studio_lexicons': [],
        'ai_studio_scenarios': [],
        'ai_studio_profiles': [],
        'ai_studio_active_profile': '',
    }

    def __init__(self):
        self._values = copy.deepcopy(self.DEFAULTS)

    def get(self, key, default=None):
        """读取偏好；未知键回退到字段默认值或调用方默认值。"""
        return self._values.get(key, self.DEFAULTS.get(key, default))

    def set(self, key, value):
        """写入已声明的偏好，忽略未知键。"""
        if key in self.DEFAULTS:
            if key == 'countdown_seconds':
                value = min(MAX_COUNTDOWN_SECONDS, max(MIN_COUNTDOWN_SECONDS, int(value)))
            elif key == 'ai_studio_lexicons':
                value = ai_studio_lexicon.normalize_libraries(value)
            elif key == 'ai_studio_scenarios':
                value = ai_studio_prompts.normalize_custom_scenarios(value)
            elif key == 'ai_studio_profiles':
                value = ai_studio_profiles.normalize_profiles(value)
            self._values[key] = value

    def update(self, mapping):
        """批量写入已声明的偏好。"""
        for key, value in dict(mapping).items():
            self.set(key, value)

    def to_dict(self) -> dict:
        """导出可序列化副本，防止调用方通过容器引用修改内部状态。"""
        return {
            k: (copy.deepcopy(v) if isinstance(v, (list, dict)) else v)
            for k, v in self._values.items()
        }

    def load_from(self, data):
        """从配置片段恢复已知字段，无法转换的值保留当前默认。"""
        if not isinstance(data, dict):
            return

        for key, default in self.DEFAULTS.items():
            if key not in data:
                continue
            value = data[key]
            try:
                if isinstance(default, bool):
                    value = bool(value)
                elif isinstance(default, int):
                    value = int(value)
                elif isinstance(default, str):
                    value = str(value)
                elif isinstance(default, (list, dict)):
                    if not isinstance(value, type(default)):
                        raise TypeError(f'期望 {type(default).__name__}')
                    value = copy.deepcopy(value)
            except (TypeError, ValueError):
                print(f'[配置] 忽略无法解析的字段 {key}={value!r}')
                continue
            self.set(key, value)


class ConfigStore(QObject):
    """合并并持久化引擎状态与应用偏好。

    界面编辑可能密集触发保存请求，例如逐字输入密钥；单次定时器会将连续请求合并，
    减少重复写盘。
    """

    SAVE_DELAY_MS = 400

    def __init__(self, path: Path, tts_engine, app_settings: AppSettings):
        super().__init__()
        self.path = Path(path)
        self.tts_engine = tts_engine
        self.app_settings = app_settings

        self._save_timer = QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.setInterval(self.SAVE_DELAY_MS)
        self._save_timer.timeout.connect(self.save)

    def save_later(self):
        """安排一次延迟保存，并合并等待期间的后续请求。"""
        self._save_timer.start()

    def flush(self):
        """立即提交仍在等待的保存请求。"""
        if self._save_timer.isActive():
            self._save_timer.stop()
            self.save()

    def load(self) -> bool:
        """读取配置并分发状态；文件不存在或解析失败时返回 ``False``。"""
        if not self.path.exists():
            return False

        try:
            with self.path.open('r', encoding='utf-8') as f:
                data = json.load(f)
            if not isinstance(data, dict):
                raise ValueError('配置文件的顶层必须是对象')
            self.tts_engine.import_persistent_state(data)
            self.app_settings.load_from(data.get('app', {}))
        except Exception:
            get_logger().exception('配置读取失败，将使用默认配置：%s', self.path)
            return False

        print(f'[配置] 已加载：{self.path}')
        return True

    def save(self) -> bool:
        """原子写入合并后的配置，成功时返回 ``True``。"""
        self._save_timer.stop()
        temp_path = None
        try:
            data = self.tts_engine.export_persistent_state()
            data['app'] = self.app_settings.to_dict()
            self.path.parent.mkdir(parents=True, exist_ok=True)
            # 旁路写入后再替换，避免进程中断留下无法解析的半截 JSON。
            with tempfile.NamedTemporaryFile(
                'w',
                encoding='utf-8',
                dir=self.path.parent,
                prefix=f'.{self.path.stem}.',
                suffix='.tmp',
                delete=False,
            ) as f:
                temp_path = Path(f.name)
                json.dump(data, f, ensure_ascii=False, indent=2)
            temp_path.replace(self.path)
            temp_path = None
        except Exception:
            get_logger().exception('配置保存失败：%s', self.path)
            return False
        finally:
            if temp_path is not None:
                temp_path.unlink(missing_ok=True)

        return True
