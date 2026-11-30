"""主题切换不重复刷新，并保持原生文字和延后显示的控件样式一致。"""

from unittest.mock import patch

from PySide6.QtGui import QColor, QPalette
from PySide6.QtTest import QTest
from qfluentwidgets import PrimaryPushButton, SpinBox, Theme, qconfig
from qfluentwidgets.common import style_sheet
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
