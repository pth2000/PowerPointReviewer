"""为讲稿审校准备独立试听，并在任务结束后释放播放器与临时文件。"""

from pathlib import Path
from uuid import uuid4

from PySide6.QtCore import QObject, QUrl, Signal
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer

from app import paths
from app.audio.playback import AudioOutputWatcher
from app.logging_setup import get_logger
from app.workspaces import TemporaryWorkspace
from tasks.preview_task import PreviewTask


class StudioAudioPreview(QObject):
    changed = Signal()
    failed = Signal(str)
    closed = Signal()

    def __init__(self, engine, playback_bus, parent):
        super().__init__(parent)
        self.engine = engine
        self.bus = playback_bus
        self.task = None
        self.player = None
        self.workspace = None
        self._requested = False
        self._closing = False
        if self.bus is not None:
            self.bus.stop_requested.connect(self._external_stop)

    def busy(self):
        return self.task is not None

    def playing(self):
        return self.player is not None and self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState

    def start(self, speech):
        if self.busy() or self.engine is None:
            return
        if self.playing():
            self.stop()
            return
        try:
            if self.player is None:
                self.player = QMediaPlayer(self)
                self.output = QAudioOutput(self)
                self.player.setAudioOutput(self.output)
                self.watcher = AudioOutputWatcher(self.player, self.output, '讲稿试听', parent=self)
                self.player.playbackStateChanged.connect(lambda _state: self.changed.emit())
                self.player.errorOccurred.connect(lambda _code, message: self.failed.emit(message))
            if self.workspace is None:
                self.workspace = TemporaryWorkspace(prefix='voice-preview-', dir=paths.PREVIEW_DIR)
            self.stop()
            self._requested = True
            target = Path(self.workspace.name) / (uuid4().hex + '.wav')
            self.task = PreviewTask(self.engine, speech, str(target), self, cached=True)
            self.task.signal_finish.connect(self._ready)
            self.task.signal_error.connect(self.failed)
            self.task.finished.connect(self._finished)
            self.task.finished.connect(self.task.deleteLater)
            self.task.start()
            self.changed.emit()
        except Exception as exc:
            self.task = None
            get_logger().exception('讲稿修改试听启动失败')
            self.failed.emit(str(exc))
            self.changed.emit()

    def _ready(self, path):
        if not self._requested or self._closing:
            return
        if self.bus is not None:
            self.bus.request_stop(self)
        self.player.setSource(QUrl.fromLocalFile(path))
        self.player.play()

    def _finished(self):
        self.task = None
        self.changed.emit()
        if self._closing:
            self.close()
            self.closed.emit()

    def stop(self):
        self._requested = False
        if self.player is not None:
            self.player.stop()
            self.player.setSource(QUrl())

    def _external_stop(self, requester):
        if requester is not self:
            self.stop()

    def close(self):
        self._closing = True
        self.stop()
        if self.task is not None:
            self.task.requestInterruption()
            return False
        if self.workspace is not None:
            try:
                self.workspace.cleanup()
            except OSError:
                get_logger().warning('讲稿试听目录暂未释放，将在下次启动重试', exc_info=True)
            self.workspace = None
        return True
