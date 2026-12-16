"""菜单图标的矢量缩放、按下状态和动作触发回归。"""

from pathlib import Path
from unittest.mock import Mock

from PySide6.QtCore import QCoreApplication, QEvent, QRect, QSize, Qt
from PySide6.QtGui import QFontDatabase, QIcon, QImage, QPainter
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QStyle, QStyleOptionViewItem, QVBoxLayout, QWidget
from qfluentwidgets import Action
from qt_test_case import QtTestCase

import resource_rc  # noqa: F401  注册项目 SVG 资源。
from ui import icons, theme
from ui.icon_menu import IconMenu


class ImportIconTests(QtTestCase):
    def test_help_icon_follows_title_ink_center_at_different_font_sizes(self):
        font_file = Path('C:/Windows/Fonts/msyh.ttc')
        if not font_file.is_file():
            self.skipTest('需要微软雅黑验证中文标题的字形对齐')
        font_id = QFontDatabase.addApplicationFont(str(font_file))
        self.addCleanup(lambda: QFontDatabase.removeApplicationFont(font_id))
        parent = QWidget()
        parent.setStyleSheet('background: white; color: black;')
        layout = QVBoxLayout(parent)
        title = theme.make_card_title('主题模式', parent)
        row, icon = theme.make_title_row(title, '切换主题')
        layout.addLayout(row)
        parent.resize(400, 80)
        self.addCleanup(parent.deleteLater)
        parent.show()

        def ink_center(widget):
            image = widget.grab().toImage()
            rows = [y for y in range(image.height())
                    if any(image.pixelColor(x, y).lightness() < 100
                           for x in range(image.width()))]
            self.assertTrue(rows, '文字或图标未绘制')
            return widget.y() + (min(rows) + max(rows)) / (2 * image.devicePixelRatio())

        for size in (9, 10, 12):
            with self.subTest(size=size):
                font = title.font()
                font.setFamily('Microsoft YaHei')
                font.setPointSize(size)
                title.setFont(font)
                self.qt.processEvents()
                self.assertLessEqual(abs(ink_center(title) - ink_center(icon)), 1.5)

    def setUp(self):
        theme.apply_theme('light', theme.DEFAULT_COLOR)
        self.menu = IconMenu()
        for source, label in (('word', '导入 Word 讲稿'), (icons.SystemIcon.DOCUMENT, '导入 JSON 讲稿'),
                              (icons.SystemIcon.FOLDER, '导入工程包'), (icons.SystemIcon.HISTORY, '历史记录列表'),
                              (icons.SystemIcon.UPDATE, '更新 PPT 讲稿')):
            action = icons.apply(Action(label), f':/image/image/{source}.svg') if isinstance(source, str) else Action(source, label)
            self.menu.addAction(action)
        self.addCleanup(self.dispose)

    def dispose(self):
        self.menu.close()
        self.menu.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        icons.refresh_all()
        theme.apply_theme('light', theme.DEFAULT_COLOR)
        self.qt.processEvents()

    def test_resource_icons_render_at_target_resolution_including_large_requests(self):
        sources = [('word', icons.themed_icon(':/image/image/word.svg'))]
        sources.extend((icon.name, icon.icon()) for icon in icons.SystemIcon)
        sources.extend((icon.name, icon.icon()) for icon in icons.FluentSystemIcon)
        for name, icon in sources:
            self.assertFalse(icon.isNull(), name)
            for size in (14, 80):
                for ratio in (1.0, 1.25, 1.5, 2.0):
                    with self.subTest(name=name, size=size, ratio=ratio):
                        pixmap = icon.pixmap(QSize(size, size), ratio)
                        self.assertEqual(pixmap.width(), round(size * ratio))
                        self.assertEqual(pixmap.height(), round(size * ratio))
                        self.assertEqual(pixmap.devicePixelRatio(), ratio)
                        self.assertFalse(pixmap.isNull())

    def test_theme_and_disabled_state_keep_resource_icons_visible(self):
        for appearance, expected in (('light', '#2c2c2c'), ('dark', '#ffffff')):
            theme.apply_theme(appearance, theme.DEFAULT_COLOR)
            icon = self.menu.actions()[0].icon()
            normal = icon.pixmap(QSize(24, 24), 1.5).toImage()
            colors = [normal.pixelColor(x, y) for y in range(normal.height()) for x in range(normal.width())]
            self.assertTrue(any(color.alpha() == 255 and color.name() == expected for color in colors))
            disabled = icon.pixmap(QSize(24, 24), 1.5, QIcon.Mode.Disabled).toImage()
            alpha = max(disabled.pixelColor(x, y).alpha() for y in range(disabled.height()) for x in range(disabled.width()))
            self.assertGreater(alpha, 100)
            self.assertLessEqual(alpha, 128)

    def _render_icon_bounds(self, row, ratio, state):
        view = self.menu.view
        delegate = view.itemDelegate()
        index = view.model().index(row, 0)
        option = QStyleOptionViewItem()
        option.initFrom(view)
        option.widget = view
        option.rect = QRect(0, 0, 240, 28)
        option.decorationSize = view.iconSize()
        option.state = state
        delegate.initStyleOption(option, index)
        slot = view.style().subElementRect(QStyle.SubElement.SE_ItemViewItemDecoration, option, view)
        image = QImage(round(240 * ratio), round(28 * ratio), QImage.Format.Format_ARGB32)
        image.setDevicePixelRatio(ratio)
        image.fill(Qt.GlobalColor.white)
        painter = QPainter(image)
        delegate.paint(painter, option, index)
        painter.end()
        points = [(x, y) for y in range(round(slot.top() * ratio), round((slot.bottom() + 1) * ratio))
                  for x in range(round(slot.left() * ratio), round((slot.right() + 1) * ratio))
                  if image.pixelColor(x, y).lightness() < 100]
        self.assertTrue(points)
        return (min(x for x, _ in points), min(y for _, y in points),
                max(x for x, _ in points), max(y for _, y in points)), slot

    def test_icon_geometry_stays_inside_its_slot_when_hovered_and_pressed(self):
        enabled = QStyle.StateFlag.State_Enabled | QStyle.StateFlag.State_Active
        pressed = enabled | QStyle.StateFlag.State_Selected | QStyle.StateFlag.State_MouseOver | QStyle.StateFlag.State_Sunken
        for row in range(self.menu.view.count()):
            for ratio in (1.0, 1.25, 1.5, 2.0):
                with self.subTest(row=row, ratio=ratio):
                    normal, slot = self._render_icon_bounds(row, ratio, enabled)
                    hover, _ = self._render_icon_bounds(row, ratio, enabled | QStyle.StateFlag.State_MouseOver)
                    held, _ = self._render_icon_bounds(row, ratio, pressed)
                    self.assertEqual(normal, hover)
                    self.assertEqual(normal, held)
                    self.assertGreaterEqual(normal[0], round(slot.left() * ratio) + 1)
                    self.assertGreaterEqual(normal[1], round(slot.top() * ratio) + 1)
                    self.assertLess(normal[2], round((slot.right() + 1) * ratio) - 1)
                    self.assertLess(normal[3], round((slot.bottom() + 1) * ratio) - 1)
                    self.assertGreaterEqual(normal[3] - normal[1] + 1, 10 * ratio)

    def test_icon_menu_renders_light_icons_in_dark_theme_for_all_actions(self):
        enabled = QStyle.StateFlag.State_Enabled | QStyle.StateFlag.State_Active
        view = self.menu.view
        delegate = view.itemDelegate()

        for appearance, bg, expect_light in (('light', Qt.GlobalColor.white, False),
                                             ('dark', Qt.GlobalColor.black, True)):
            theme.apply_theme(appearance, theme.DEFAULT_COLOR)
            self.qt.processEvents()
            for row in range(view.count()):
                with self.subTest(appearance=appearance, row=row):
                    index = view.model().index(row, 0)
                    option = QStyleOptionViewItem()
                    option.initFrom(view)
                    option.widget = view
                    option.rect = QRect(0, 0, 240, 28)
                    option.decorationSize = view.iconSize()
                    option.state = enabled
                    delegate.initStyleOption(option, index)
                    slot = view.style().subElementRect(QStyle.SubElement.SE_ItemViewItemDecoration, option, view)
                    image = QImage(240, 28, QImage.Format.Format_ARGB32)
                    image.fill(bg)
                    painter = QPainter(image)
                    delegate.paint(painter, option, index)
                    painter.end()
                    pixels = [
                        image.pixelColor(x, y).lightness()
                        for y in range(slot.top(), slot.bottom() + 1)
                        for x in range(slot.left(), slot.right() + 1)
                    ]
                    if expect_light:
                        self.assertTrue(any(level > 200 for level in pixels), f'深色模式下第 {row} 项图标未绘制为白色')
                    else:
                        self.assertTrue(any(level < 100 for level in pixels), f'浅色模式下第 {row} 项图标未绘制为深色')

    def test_press_does_not_trigger_until_release_and_disabled_action_stays_disabled(self):
        action = self.menu.actions()[0]
        callback = Mock()
        action.triggered.connect(callback)
        self.menu.show()
        self.qt.processEvents()
        rect = self.menu.view.visualItemRect(action.property('item'))
        QTest.mousePress(self.menu.view.viewport(), Qt.MouseButton.LeftButton, pos=rect.center())
        callback.assert_not_called()
        QTest.mouseRelease(self.menu.view.viewport(), Qt.MouseButton.LeftButton, pos=rect.center())
        callback.assert_called_once()
        action.setEnabled(False)
        self.menu.show()
        self.qt.processEvents()
        rect = self.menu.view.visualItemRect(action.property('item'))
        QTest.mouseClick(self.menu.view.viewport(), Qt.MouseButton.LeftButton, pos=rect.center())
        callback.assert_called_once()
