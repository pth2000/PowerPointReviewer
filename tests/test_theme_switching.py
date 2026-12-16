"""主题切换不重复刷新，并保持原生文字和延后显示的控件样式一致。"""

from unittest.mock import patch

from PySide6.QtCore import QPoint
from PySide6.QtGui import QColor, QImage, QPainter, QPalette
from PySide6.QtTest import QTest
from qfluentwidgets import (
    FluentIcon,
    PrimaryDropDownPushButton,
    PrimaryPushButton,
    PrimarySplitPushButton,
    PrimaryToolButton,
    SpinBox,
    Theme,
    qconfig,
)
from qfluentwidgets.common import style_sheet
from qfluentwidgets.common.style_sheet import ThemeColor
from test_sync_playback import SyncPlaybackFixture

from ui import theme


class ThemeSwitchingTests(SyncPlaybackFixture):
    def setUp(self):
        super().setUp()
        mode = qconfig.get(qconfig.themeMode).value.lower()
        color = qconfig.get(qconfig.themeColor).name()
        self.addCleanup(theme.apply_theme, mode, color)

    def test_mode_and_color_changes_share_one_refresh_and_unchanged_values_do_not_refresh(self):
        theme.apply_theme('light', theme.DEFAULT_COLOR)
        with patch.object(style_sheet, 'updateStyleSheet', wraps=style_sheet.updateStyleSheet) as refresh:
            theme.apply_theme('dark', '#217346')
            refresh.assert_called_once_with(True)
            refresh.reset_mock()
            theme.apply_theme('dark', '#217346')
            refresh.assert_not_called()
        self.assertEqual(qconfig.theme, Theme.DARK)
        self.assertEqual(qconfig.get(qconfig.themeColor), QColor('#217346'))

    def test_native_labels_hidden_pages_and_new_controls_follow_theme(self):
        theme.apply_theme('light', theme.DEFAULT_COLOR)
        self.page.show()
        self.settings.hide()
        self.qt.processEvents()
        label = self.page.notesPathShowLabel
        font = label.font()
        application_palette = self.qt.palette()
        theme.apply_theme('dark', theme.DEFAULT_COLOR)
        self.qt.processEvents()
        self.assertEqual(self.qt.palette(), application_palette)
        self.assertEqual(label.palette().color(QPalette.ColorRole.WindowText), QColor('#ffffff'))
        self.assertEqual(label.font(), font)
        self.assertNotIn('QLabel', self.qt.styleSheet())
        self.assertIn('app-accent-text', self.page.playButton.styleSheet())

        self.settings.show()
        field = next(widget for widget in self.settings.dynamic_option_widgets.values()
                     if isinstance(widget, SpinBox))
        self.settings.bgScrollArea.ensureWidgetVisible(field)
        QTest.qWait(30)
        self.assertFalse(field.property('dirty-qss'))
        self.assertEqual(field.styleSheet(), style_sheet.getStyleSheet(style_sheet.styleSheetManager.source(field)))
        self.assertTrue(field.lineEdit().text())
        self.assertGreater(field.lineEdit().width(), 20)

        button = PrimaryPushButton('确认', self.settings)
        button.show()
        self.qt.processEvents()
        self.assertIn('app-accent-text', button.styleSheet())
        self.assertIn('color: white;', button.styleSheet())
        theme.apply_theme('light', theme.DEFAULT_COLOR)
        self.page.show()
        self.qt.processEvents()
        self.assertEqual(label.palette().color(QPalette.ColorRole.WindowText), QColor('#000000'))
        self.assertEqual(label.font(), font)
        self.assertIn('color: white;', button.styleSheet())

    def test_dark_theme_primary_buttons_keep_white_icons_and_dropdown_arrows(self):
        theme.apply_theme('dark', theme.DEFAULT_COLOR)
        self.page.show()
        self.qt.processEvents()

        def render_lightnesses(widget, rect=None):
            image = QImage(widget.size(), QImage.Format.Format_ARGB32)
            image.fill(QColor(theme.DEFAULT_COLOR))
            painter = QPainter(image)
            widget.render(painter, QPoint(0, 0))
            painter.end()
            x0, y0, x1, y1 = rect or (4, 4, widget.width() - 4, widget.height() - 4)
            return [
                image.pixelColor(x, y).lightness()
                for y in range(max(0, y0), min(image.height(), y1))
                for x in range(max(0, x0), min(image.width(), x1))
            ]

        drop_levels = render_lightnesses(self.page.getFileButton.dropButton)
        self.assertTrue(any(level > 200 for level in drop_levels), '深色模式下主页下拉箭头未绘制为白色')
        self.assertFalse(any(level < 60 for level in drop_levels), '深色模式下主页下拉箭头不应出现黑色像素')

        primary_push = PrimaryPushButton(FluentIcon.ACCEPT, '确认', self.page)
        primary_push.resize(primary_push.sizeHint())
        primary_tool = PrimaryToolButton(FluentIcon.SEND, self.page)
        primary_tool.resize(36, 32)
        primary_dropdown = PrimaryDropDownPushButton('操作', self.page)
        primary_dropdown.resize(primary_dropdown.sizeHint())
        for widget in (primary_push, primary_tool, primary_dropdown):
            self.addCleanup(widget.deleteLater)
            widget.show()
        self.qt.processEvents()

        checks = (
            ('PrimaryPushButton', primary_push, (8, 4, 30, primary_push.height() - 4)),
            ('PrimaryToolButton', primary_tool, None),
            ('PrimaryDropDownPushButton', primary_dropdown,
             (primary_dropdown.width() - 26, 4, primary_dropdown.width() - 6, primary_dropdown.height() - 4)),
        )
        for name, widget, rect in checks:
            with self.subTest(widget=name):
                levels = render_lightnesses(widget, rect=rect)
                self.assertTrue(any(level > 200 for level in levels), f'深色模式下 {name} 图标未绘制为白色')
                self.assertFalse(any(level < 60 for level in levels), f'深色模式下 {name} 不应出现黑色图标像素')

    def test_accent_split_button_divider_updates_when_theme_color_changes(self):
        theme.apply_theme('dark', '#0078D4')
        button = PrimarySplitPushButton('导入', self.page)
        self.addCleanup(button.deleteLater)
        button.show()
        self.qt.processEvents()
        blue_divider = ThemeColor.LIGHT_3.color().name()
        self.assertIn(f'border-right: 1px solid {blue_divider};', button.styleSheet())

        theme.apply_theme('dark', '#E81123')
        self.qt.processEvents()
        red_divider = ThemeColor.LIGHT_3.color().name()
        self.assertNotEqual(blue_divider, red_divider)
        self.assertIn(f'border-right: 1px solid {red_divider};', button.styleSheet())
        self.assertNotIn(f'border-right: 1px solid {blue_divider};', button.styleSheet())
