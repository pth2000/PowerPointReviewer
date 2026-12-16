"""在后台检查并下载新版本。"""

from PySide6.QtCore import QThread, Signal

from app.logging_setup import get_logger
from app.updates import manager as updater


class UpdateCheckTask(QThread):
    """按优先级依次查询各发布源上的最新版本。"""

    # 状态为 unmanaged、latest、available 或 error，附带更新信息或错误详情
    checked = Signal(str, object)

    def run(self):
        errors = []
        for index in range(updater.source_count()):
            if self.isInterruptionRequested():
                return
            try:
                manager = updater.create_manager(index)
                if manager is None:
                    if not self.isInterruptionRequested():
                        self.checked.emit('unmanaged', None)
                    return
                info = manager.check_for_updates()
            except Exception as e:
                if self.isInterruptionRequested():
                    return
                get_logger().warning('检查更新失败：%s', updater.source_name(index), exc_info=True)
                errors.append(f'{updater.source_name(index)}：{e}')
                continue
            if self.isInterruptionRequested():
                return
            updater.use_source(index)
            self.checked.emit('available' if info else 'latest', info)
            return
        if not self.isInterruptionRequested():
            self.checked.emit('error', '；'.join(errors) or '未知错误')


class UpdateDownloadTask(QThread):
    """下载更新包并报告进度。"""

    progress = Signal(int)
    downloaded = Signal(object, str)

    def __init__(self, info, parent=None):
        super().__init__(parent)
        self.info = info

    def run(self):
        try:
            manager = updater.create_manager()
            if manager is None:
                if not self.isInterruptionRequested():
                    self.downloaded.emit(self.info, '当前运行方式不支持在线更新。')
                return
            kwargs = {'cancelled': self.isInterruptionRequested} if getattr(manager, 'supports_cancel', False) else {}
            manager.download_updates(
                self.info,
                lambda value: self.progress.emit(int(value)),
                **kwargs,
            )
        except InterruptedError:
            return
        except Exception as e:
            if self.isInterruptionRequested():
                return
            get_logger().exception('下载更新失败')
            self.downloaded.emit(self.info, str(e))
            return
        if self.isInterruptionRequested():
            return
        self.downloaded.emit(self.info, '')
