"""独立对话框的公共基类。"""

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QPainter
from PySide6.QtWidgets import QDialog, QLayout, QVBoxLayout, QWidget
from qfluentwidgets import PlainTextEdit, PushButton, qconfig

from ui import theme
from ui.scrolling import configure_reading_scroll


def show_error_details(parent, message):
    """在可滚动窗口中保留服务原始响应，便于定位失败原因。"""
    dialog = ThemedDialog(parent)
    dialog.setWindowTitle('错误详情')
    dialog.configure_workspace_size(680, 440, minimum=(480, 320))
    layout = QVBoxLayout(dialog)
    detail = PlainTextEdit(dialog)
    configure_reading_scroll(detail)
    detail.setReadOnly(True)
    detail.setPlainText(message)
    layout.addWidget(detail)
    close_button = PushButton('关闭', dialog)
    close_button.clicked.connect(dialog.accept)
    layout.addWidget(close_button, alignment=Qt.AlignmentFlag.AlignRight)
    dialog.exec()
    dialog.deleteLater()


class ThemedDialog(QDialog):
    """背景与系统标题栏跟随应用明暗主题的对话框。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        qconfig.themeChanged.connect(self._on_theme_changed)

    def create_form_layout(self, width, margins, spacing, *, fixed_height=True):
        """小型表单按内容确定尺寸，禁用最大化和手动缩放。"""
        self.setWindowFlag(Qt.WindowType.WindowMaximizeButtonHint, False)
        self.setWindowFlag(Qt.WindowType.MSWindowsFixedSizeDialogHint, True)
        self.setSizeGripEnabled(False)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        self.form_column = QWidget(self)
        self.form_column.setFixedWidth(width)
        outer.addWidget(self.form_column)
        if fixed_height:
            outer.setSizeConstraint(QLayout.SizeConstraint.SetFixedSize)
        layout = QVBoxLayout(self.form_column)
        layout.setContentsMargins(*margins)
        layout.setSpacing(spacing)
        return layout

    def configure_workspace_size(self, width, height, *, minimum):
        """工作面板允许最大化，初始尺寸和缩放下限适配可用桌面。"""
        self._workspace_minimum = QSize(*minimum)
        self._workspace_handle = None
        screen = self.parentWidget().screen() if self.parentWidget() else self.screen()
        self.setWindowFlag(Qt.WindowType.WindowMaximizeButtonHint, True)
        self._fit_workspace_screen(screen, preferred=QSize(width, height))

    def _fit_workspace_screen(self, screen, *, preferred=None):
        if screen is None:
            return
        area = screen.availableGeometry()
        available = QSize(max(1, area.width() - 32), max(1, area.height() - 48))
        self.setMinimumSize(self._workspace_minimum.boundedTo(available))
        if preferred is not None or not self.isMaximized():
            self.resize((preferred or self.size()).boundedTo(available))

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.fillRect(self.rect(), theme.window_background())

    def showEvent(self, event):
        self._apply_title_bar_theme()
        super().showEvent(event)
        if hasattr(self, '_workspace_minimum'):
            handle = self.windowHandle()
            if handle is not None and handle is not self._workspace_handle:
                handle.screenChanged.connect(self._fit_workspace_screen)
                self._workspace_handle = handle
            self._fit_workspace_screen(handle.screen() if handle else self.screen())

    def _on_theme_changed(self, *_):
        self._apply_title_bar_theme()
        self.update()

    def _apply_title_bar_theme(self):
        """设置系统标题栏的明暗。"""
        theme.apply_title_bar_theme(self)
