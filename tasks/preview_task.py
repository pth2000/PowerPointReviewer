"""在后台生成单条试听音频，句子试听可复用配音缓存。"""

from pathlib import Path

from PySide6.QtCore import QThread, Signal

from app.logging_setup import get_logger


class PreviewTask(QThread):
    """在后台生成单条试听音频，避免 TTS 请求阻塞界面。"""

    signal_finish = Signal(str)
    signal_error = Signal(str)

    def __init__(self, tts_engine, text, path, parent=None, *, cached=False):
        super().__init__(parent)
        self.tts_engine = tts_engine.snapshot()
        self.text = text
        self.path = path
        self.cached = cached

    def run(self):
        """生成试听文件，并通过成功或错误信号返回结果。"""
        try:
            if self.cached:
                self.tts_engine.validate_generation_settings()
                _, content, _ = self.tts_engine.prepare_sentence(self.text, cancelled=self.isInterruptionRequested)
                if self.isInterruptionRequested():
                    return
                Path(self.path).write_bytes(content)
            else:
                self.tts_engine.save_file(self.text, self.path, cancelled=self.isInterruptionRequested)
            if not self.isInterruptionRequested():
                self.signal_finish.emit(self.path)
        except InterruptedError:
            return
        except Exception as e:
            if self.isInterruptionRequested():
                return
            get_logger().exception('试听配音生成失败')
            self.signal_error.emit(str(e))
