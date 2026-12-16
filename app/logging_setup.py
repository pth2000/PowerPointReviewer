"""汇集应用日志、标准流与未捕获异常，脱敏后写入滚动日志文件。"""

import ctypes
import logging
import re
import sys
import threading
import traceback
from logging.handlers import RotatingFileHandler

from PySide6.QtCore import QtMsgType, qInstallMessageHandler
from PySide6.QtGui import QGuiApplication

from app import paths

LOGGER_NAME = 'pptreviewer'

_configured = False


def get_logger() -> logging.Logger:
    """返回应用日志器。"""
    return logging.getLogger(LOGGER_NAME)


def log_error(context, detail=''):
    """保存用户可见的失败；仍处于 except 内时一并保留完整堆栈。"""
    get_logger().error(
        '%s%s',
        context,
        f'：{detail}' if detail else '',
        exc_info=sys.exc_info()[0] is not None,
        stacklevel=2,
    )


def _redact(text):
    text = re.sub(r'(?i)(\b(?:Bearer|Basic)\s+)[A-Za-z0-9._~+/=-]+', r'\1***', text)
    fields = r'(?:api[_-]?key|token|password|passwd|client[_-]?secret|ocp-apim-subscription-key)'
    text = re.sub(rf"""(?ix)({fields}["']?\s*[:=]\s*)(["'])(.*?)\2""", r'\1\2***\2', text)
    text = re.sub(rf"""(?ix)({fields}["']?\s*[:=]\s*)([^\s,;&"'}}]+)""", r'\1***', text)
    text = re.sub(r'(?i)(https?://)[^\s/@:]+:[^\s/@]+@', r'\1***@', text)
    return re.sub(r'\bsk-[A-Za-z0-9_-]{12,}\b', '***', text)


# 来源列宽度，超出部分从左侧截断
_SOURCE_WIDTH = 22


def _caller_module() -> str:
    """取调用 print 的模块名。

    print 是 C 函数、不产生 Python 栈帧，因此从本函数向上数两层即调用点：
    0 为本函数、1 为 write、2 为调用 print 的代码。
    比解析文本前缀可靠，也能覆盖没有写前缀的调用。
    """
    try:
        frame = sys._getframe(2)
    except (ValueError, AttributeError):
        return 'stdout'
    name = frame.f_globals.get('__name__', 'stdout')
    return name or 'stdout'


class _SourceFilter(logging.Filter):
    """确保每条记录都带 source 字段。

    经标准流捕获的记录已在写入时指定来源；直接调用 logger 的记录回落到
    logging 自带的模块名。
    """

    def filter(self, record):
        if (
            not record.name.startswith(
                ('pptreviewer', 'app.', 'ui.', 'tasks.', 'engines.', 'tts_engine')
            )
            and record.levelno < logging.WARNING
        ):
            return False
        text = record.getMessage()
        if record.exc_info:
            text += '\n' + ''.join(traceback.format_exception(*record.exc_info)).rstrip()
            record.exc_info = None
            record.exc_text = None
        record.msg, record.args = _redact(text), ()
        if record.stack_info:
            record.stack_info = _redact(record.stack_info)
        source = str(getattr(record, 'source', None) or record.module)
        if len(source) > _SOURCE_WIDTH:
            source = '…' + source[-(_SOURCE_WIDTH - 1) :]
        record.source = source
        return True


class _StreamToLog:
    """按线程缓冲标准流，同时保留源码运行时的控制台输出。"""

    def __init__(self, original, level: int):
        self._original = original
        self._level = level
        self._buffers = {}
        self._lock = threading.RLock()

    def write(self, text):
        if self._original is not None:
            try:
                self._original.write(text)
            except Exception:
                pass

        with self._lock:
            key = threading.get_ident()
            buffer, source = self._buffers.get(key, ('', _caller_module()))
            lines = (buffer + text).split('\n')
            for line in lines[:-1]:
                if line.strip():
                    get_logger().log(self._level, line.rstrip(), extra={'source': source})
            if lines[-1]:
                self._buffers[key] = (lines[-1], source)
            else:
                self._buffers.pop(key, None)
        return len(text)

    def flush(self):
        with self._lock:
            pending, self._buffers = self._buffers, {}
            for line, source in pending.values():
                if line.strip():
                    get_logger().log(self._level, line.rstrip(), extra={'source': source})
        if self._original is not None:
            try:
                self._original.flush()
            except Exception:
                pass

    def isatty(self) -> bool:
        try:
            return bool(self._original is not None and self._original.isatty())
        except Exception:
            return False


def _install_excepthooks() -> None:
    """把主线程与子线程的未捕获异常写进日志。

    QThread 中抛出的异常原本只写往已关闭的控制台，表现为任务无声中断。
    """

    def handle_main(exc_type, exc_value, exc_tb):
        if issubclass(exc_type, KeyboardInterrupt):
            sys.__excepthook__(exc_type, exc_value, exc_tb)
            return
        get_logger().error(
            '未捕获异常\n%s',
            ''.join(traceback.format_exception(exc_type, exc_value, exc_tb)).rstrip(),
            extra={'source': '!异常'},
        )

    def handle_thread(args):
        if issubclass(args.exc_type, SystemExit):
            return
        name = args.thread.name if args.thread is not None else '未知线程'
        get_logger().error(
            '线程 %s 未捕获异常\n%s',
            name,
            ''.join(
                traceback.format_exception(args.exc_type, args.exc_value, args.exc_traceback)
            ).rstrip(),
            extra={'source': '!异常'},
        )

    def handle_unraisable(args):
        get_logger().error(
            '无法传播的异常：%s',
            args.err_msg or type(args.object).__name__,
            exc_info=(args.exc_type, args.exc_value, args.exc_traceback),
            extra={'source': '!异常'},
        )

    sys.excepthook = handle_main
    threading.excepthook = handle_thread
    sys.unraisablehook = handle_unraisable


def _install_qt_messages():
    def handle(kind, context, message):
        level = {
            QtMsgType.QtWarningMsg: logging.WARNING,
            QtMsgType.QtCriticalMsg: logging.ERROR,
            QtMsgType.QtFatalMsg: logging.CRITICAL,
        }.get(kind)
        if level:
            get_logger().log(
                level,
                '%s%s',
                message,
                f'（{context.function}）' if context.function else '',
                extra={'source': 'Qt'},
            )

    qInstallMessageHandler(handle)


def log_display():
    """记录屏幕缩放与进程的 DPI 感知等级，用于排查高分屏显示问题。

    需在 QApplication 创建之后调用。
    """
    logger = get_logger()
    banner = {'source': '启动'}
    for screen in QGuiApplication.screens():
        size = screen.geometry()
        logger.info(
            '屏幕 %s %dx%d 逻辑DPI %.0f 缩放 %.2f',
            screen.name(),
            size.width(),
            size.height(),
            screen.logicalDotsPerInch(),
            screen.devicePixelRatio(),
            extra=banner,
        )
    if sys.platform != 'win32':
        return
    try:
        user32 = ctypes.WinDLL('user32')
        user32.GetThreadDpiAwarenessContext.argtypes = []
        user32.GetThreadDpiAwarenessContext.restype = ctypes.c_void_p
        user32.GetAwarenessFromDpiAwarenessContext.argtypes = [ctypes.c_void_p]
        user32.GetAwarenessFromDpiAwarenessContext.restype = ctypes.c_int
        user32.AreDpiAwarenessContextsEqual.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        user32.AreDpiAwarenessContextsEqual.restype = ctypes.c_int
        context = user32.GetThreadDpiAwarenessContext()
        level = user32.GetAwarenessFromDpiAwarenessContext(context)
        per_monitor_v2 = bool(user32.AreDpiAwarenessContextsEqual(context, ctypes.c_void_p(-4)))
        logger.info('DPI 感知等级 %s，每显示器 V2 %s', level, per_monitor_v2, extra=banner)
    except Exception as e:
        logger.info('DPI 感知等级读取失败：%s', e, extra=banner)


def setup(version: str = '', *, max_bytes: int = 1024 * 1024, backup_count: int = 3):
    """初始化日志，重复调用无副作用。"""
    global _configured
    if _configured:
        return get_logger()

    paths.LOG_DIR.mkdir(parents=True, exist_ok=True)

    logger = get_logger()
    logger.setLevel(logging.DEBUG)
    # 不向 root 传播，第三方库配置 root 时不会产生重复记录
    logger.propagate = False

    handler = RotatingFileHandler(
        paths.LOG_FILE, maxBytes=max_bytes, backupCount=backup_count, encoding='utf-8'
    )
    handler.setFormatter(
        logging.Formatter(
            f'%(asctime)s %(levelname)-7s %(source)-{_SOURCE_WIDTH}s %(message)s',
            datefmt='%Y-%m-%d %H:%M:%S',
        )
    )
    handler.addFilter(_SourceFilter())
    logger.addHandler(handler)
    logging.getLogger().addHandler(handler)
    for name in ('app', 'ui', 'tasks', 'engines', 'tts_engine'):
        logging.getLogger(name).setLevel(logging.DEBUG)

    # logging 默认把处理器异常打印到 stderr，而 stderr 已被本模块接管，会形成递归
    logging.raiseExceptions = False

    sys.stdout = _StreamToLog(sys.stdout, logging.INFO)
    sys.stderr = _StreamToLog(sys.stderr, logging.ERROR)
    _install_excepthooks()
    _install_qt_messages()

    _configured = True
    banner = {'source': '启动'}
    logger.info('=' * 60, extra=banner)
    logger.info(
        'PowerPointReviewer %s（%s）',
        version or '未知版本',
        '打包运行' if getattr(sys, 'frozen', False) else '源码运行',
        extra=banner,
    )
    logger.info(
        'Python %s / 日志上限 %.1f MB × %d 个备份',
        sys.version.split()[0],
        max_bytes / 1024 / 1024,
        backup_count + 1,
        extra=banner,
    )
    logger.info('应用根目录 %s', paths.APP_ROOT, extra=banner)
    logger.info('数据目录 %s', paths.DATA_ROOT, extra=banner)
    return logger
