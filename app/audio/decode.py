"""复用 Qt 解码和重采样配音，保留短句字幕的时间信息。"""

import threading
import wave
from io import BytesIO
from pathlib import Path

from PySide6.QtCore import QCoreApplication, QEventLoop, QTimer, QUrl
from PySide6.QtMultimedia import QAudioDecoder, QAudioFormat
from shiboken6 import delete

from app.audio.captions import read_captions, transfer_captions
from app.audio.processing import _read_wav

_standalone_app = None
EDGE_SAMPLE_RATE = 24000


def _ensure_qt_app():
    global _standalone_app
    if QCoreApplication.instance() is None:
        if threading.current_thread() is not threading.main_thread():
            raise RuntimeError('音频处理组件尚未初始化，请重启程序后重试。')
        _standalone_app = QCoreApplication([])


def decode_pcm(
    source,
    *,
    sample_rate,
    channels,
    on_chunk,
    timeout_ms,
    timeout_message,
    cancelled=None,
    poll_interval_ms=100,
    invalid_message='无法读取这段音频，请重新生成后再试。',
    incomplete_message='无法准备这段音频。',
    cancelled_message='已取消',
    error_prefix='',
):
    """在当前线程用 Qt 同步解码音频并流式回调 PCM16 数据，确保 QObject 同线程销毁。"""
    _ensure_qt_app()
    if cancelled is not None and cancelled():
        raise InterruptedError(cancelled_message)

    loop = QEventLoop()
    decoder = QAudioDecoder(loop)
    timer = QTimer(loop)
    timer.setSingleShot(True)
    poll = QTimer(loop) if cancelled is not None else None
    output_format = QAudioFormat()
    output_format.setSampleRate(sample_rate)
    output_format.setChannelCount(channels)
    output_format.setSampleFormat(QAudioFormat.SampleFormat.Int16)
    decoder.setAudioFormat(output_format)
    errors, completed = [], []

    def fail(message):
        errors.append(str(message or '').strip() or invalid_message)
        decoder.stop()
        loop.quit()

    def receive():
        if errors or (cancelled is not None and cancelled()):
            return
        try:
            buffer = decoder.read()
            if not buffer.isValid() or buffer.format() != output_format:
                raise RuntimeError(invalid_message)
            on_chunk(bytes(buffer.constData()))
        except Exception as exc:
            fail(str(exc))

    def finish():
        completed.append(True)
        loop.quit()

    def on_error(error):
        if error != QAudioDecoder.Error.NoError:
            fail(decoder.errorString())

    decoder.bufferReady.connect(receive)
    decoder.finished.connect(finish)
    decoder.error.connect(on_error)
    timer.timeout.connect(lambda: fail(timeout_message))
    if poll is not None:
        poll.timeout.connect(lambda: loop.quit() if cancelled() else None)
    try:
        decoder.setSource(QUrl.fromLocalFile(str(Path(source).resolve())))
        timer.start(timeout_ms)
        if poll is not None:
            poll.start(poll_interval_ms)
        decoder.start()
        if not errors and not completed and not (cancelled is not None and cancelled()):
            loop.exec()
    finally:
        timer.stop()
        if poll is not None:
            poll.stop()
        decoder.stop()
        # 解码器、计时器和事件循环必须在创建它们的线程内销毁。
        delete(loop)
    if cancelled is not None and cancelled():
        raise InterruptedError(cancelled_message)
    if errors:
        raise RuntimeError(error_prefix + errors[0])
    if not completed:
        raise RuntimeError(incomplete_message)


def decode_edge_wav(path, cancelled=None):
    # 模块在 Edge 启用留白时加载；不需要音频设备，也不播放音频。
    pcm = bytearray()
    # Edge 服务的原始音频为 24 kHz 单声道；明确输出 PCM16。
    decode_pcm(
        path,
        sample_rate=EDGE_SAMPLE_RATE,
        channels=1,
        on_chunk=pcm.extend,
        timeout_ms=30000,
        timeout_message='音频解码超时，请重试。',
        cancelled=cancelled,
        invalid_message='无法处理这段配音，请重新生成后重试。',
        incomplete_message='Edge 配音不完整，请重新生成后重试。',
        cancelled_message='配音生成已停止',
        error_prefix='Edge 配音处理失败：',
    )
    if not pcm or len(pcm) % 2:
        raise RuntimeError('Edge 配音不完整，请重新生成后重试。')
    output = BytesIO()
    with wave.open(output, 'wb') as writer:
        writer.setnchannels(1)
        writer.setsampwidth(2)
        writer.setframerate(EDGE_SAMPLE_RATE)
        writer.writeframes(pcm)
    return output.getvalue()


def decode_wav(source, target, cancelled=lambda: False, *, normalize=False):
    """优先直接使用 PCM WAV；其余格式交给随程序附带的 Qt 解码。"""
    source, target = Path(source), Path(target)
    if not normalize and source.suffix.lower() == '.wav':
        try:
            content = source.read_bytes()
            params, _pcm = _read_wav(content)
            if params.sampwidth == 2 and params.nchannels in (1, 2):
                target.write_bytes(content)
                return
        except (OSError, RuntimeError):
            pass
    try:
        with wave.open(str(target), 'wb') as writer:
            writer.setnchannels(1)
            writer.setsampwidth(2)
            writer.setframerate(48000)
            decode_pcm(
                source,
                sample_rate=48000,
                channels=1,
                on_chunk=writer.writeframesraw,
                timeout_ms=60000,
                timeout_message='音频准备超时，请重试。',
                cancelled=cancelled,
                poll_interval_ms=100,
                invalid_message='无法读取这段音频，请重新生成后再试。',
                incomplete_message='无法准备这段音频。',
                cancelled_message='已取消',
            )
        content = target.read_bytes()
        _read_wav(content)
        if read_captions(source):
            target.write_bytes(transfer_captions(source, content))
    except BaseException:
        target.unlink(missing_ok=True)
        raise
